"""Unit cases and the two entry points used by deploy/topology/smoke.sh."""
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

import topology_agent as agent


DEST = "127.0.0.3"
SRC = "127.0.0.2"
PORT = 50051
UID = "fixture-payment"
KEY = ("a42", (DEST, PORT), (SRC, 41101))


def pod(service, uid, ip):
    return {"metadata": {"namespace": "boutique", "labels": {"app": service}, "uid": uid},
            "status": {"phase": "Running", "podIP": ip}}


def owners():
    return agent.pod_map([pod("paymentservice", UID, DEST),
                          pod("checkoutservice", "fixture-checkout", SRC)])


class SocketObservations(unittest.TestCase):
    def test_mapped_v4_cookie_and_two_counters(self):
        base = f"0 0 [::ffff:{DEST}]:50051 [::ffff:{SRC}]:41101 sk:a42 "
        result = agent.socket_counters(base + "bytes_acked:1 bytes_received:29 bytes_sent:13", PORT)
        self.assertEqual({KEY: (29, 13)}, result)
        for suffix in ("bytes_acked:1", "bytes_received:29", "bytes_sent:13",
                       "bytes_received:1 bytes_sent:0"):
            self.assertEqual({}, agent.socket_counters(base + suffix, PORT))
        self.assertEqual({}, agent.socket_counters(base + "bytes_received:1 bytes_sent:1", 8080))

    def test_pod_lists_reject_ambiguous_foreign_terminating_and_host_addresses(self):
        rows = [pod("paymentservice", str(i), f"10.1.0.{i}") for i in range(1, 9)]
        rows[1]["metadata"]["namespace"] = "monitoring"
        rows[2]["metadata"]["deletionTimestamp"] = "now"
        rows[3]["metadata"]["labels"]["app"] = "loadgenerator"
        rows[4]["status"]["phase"] = "Pending"
        rows[5]["spec"] = {"hostNetwork": True}
        rows[6]["status"]["podIP"] = "10.1.0.1"
        rows[7]["status"]["podIPs"] = [{"ip": "10.1.0.8"}, {"ip": "fd00::8"}]
        result = agent.pod_map(rows)
        self.assertIsNone(result["10.1.0.1"])
        self.assertEqual({key for key, value in result.items() if value}, {"10.1.0.8", "fd00::8"})

    def test_new_caller_only_emitted_with_data_and_unambiguous_current_ip(self):
        from urllib.parse import parse_qs, urlsplit
        self.assertEqual(parse_qs(urlsplit(agent.POD_LIST).query), {"fieldSelector": ["status.phase=Running"]})
        caller = pod("seasonal-shopper", "caller-uid", SRC)
        receiver = pod("paymentservice", UID, DEST)
        mapping = agent.pod_map([caller, receiver])
        self.assertEqual([], agent.observations("paymentservice", UID, {}, mapping))
        peer, = agent.observations("paymentservice", UID, {KEY: (7, 4)}, mapping)
        self.assertEqual(("seasonal-shopper", "caller-uid"), (peer["source"], peer["source_pod_uid"]))
        for name in ("redis-cart", "loadgenerator", "-caller", "UPPER", "a.b", "a" * 64, ""):
            blocked = pod(name, "other", SRC)
            for rows in ([blocked, receiver], [caller, blocked, receiver], [blocked, caller, receiver]):
                self.assertFalse(agent.pod_map(rows).get(SRC), name)
        self.assertEqual(("a"*63, "uid"), agent.pod_map([pod("a"*63, "uid", SRC)])[SRC])

    def test_map_requires_receiver_uid_and_different_known_caller(self):
        for mapping in ({}, {DEST: ("paymentservice", UID)}, {**owners(), SRC: ("paymentservice", UID)},
                        {**owners(), DEST: ("paymentservice", "old-uid")}):
            self.assertEqual([], agent.observations("paymentservice", UID, {KEY: (7, 4)}, mapping))

    def test_only_changed_sockets_new_cookie_or_reappearing_socket(self):
        state = {}
        key2 = ("a43", KEY[1], KEY[2])
        frames = [{KEY: (7, 4)}, {KEY: (7, 4)}, {KEY: (7, 6)}, {key2: (7, 6)}, {}, {key2: (7, 6)}]
        with patch.object(agent, "read_sockets", side_effect=frames), \
                patch.object(agent, "read_pods", return_value=owners()) as pods, \
                patch.object(agent, "post") as post:
            for _ in frames:
                agent.tick("paymentservice", UID, state, None)
        self.assertEqual(4, pods.call_count)
        self.assertEqual([4, 6, 6, 6], [c.args[0]["peers"][0]["bytes_sent"] for c in post.call_args_list])

    def test_failed_mapping_does_not_retimestamp_idle_socket(self):
        state = {}
        with patch.object(agent, "read_sockets", return_value={KEY: (7, 4)}), \
                patch.object(agent, "read_pods", side_effect=OSError("unavailable")), \
                patch.object(agent, "post") as post:
            with self.assertRaises(OSError):
                agent.tick("paymentservice", UID, state, None)
            agent.tick("paymentservice", UID, state, None)
            post.assert_not_called()


def listener(port):
    sock = socket.socket()
    sock.bind((DEST, port))
    sock.listen()
    sock.settimeout(60)
    return sock


def fixture():
    # All traffic stays on loopback in one disposable Linux network namespace.
    service, control = listener(PORT), listener(50052)
    pairs = []
    for i, (ip, request, reply) in enumerate([
        (SRC, b"R"*29, b"S"*13),            # application
        (SRC, b"", b""),                    # connected, no payload
        (SRC, b"X"*7, b""),                 # one direction only
        ("127.0.0.4", b"R"*11, b"S"*3),     # unknown peer
    ]):
        client = socket.socket()
        client.bind((ip, 41101+i))
        client.connect(service.getsockname())
        server, _ = service.accept()
        pairs.append((client, server))
        if request:
            client.sendall(request)
            assert server.recv(len(request), socket.MSG_WAITALL) == request
        if reply:
            server.sendall(reply)
            assert client.recv(len(reply), socket.MSG_WAITALL) == reply
    print("fixture ready", flush=True)
    trigger, _ = control.accept()
    client, server = pairs[0]
    client.sendall(b"more")
    assert server.recv(4, socket.MSG_WAITALL) == b"more"
    trigger.sendall(b"1")
    trigger.close()
    control.accept()  # keep sockets open until observer exits


def verify_live():
    print(next(l.strip() for l in Path("/proc/self/status").read_text().splitlines()
               if l.startswith("CapEff:")))
    previous, sent = {}, []

    def sample():
        agent.tick("paymentservice", UID, previous, None)

    with patch.object(agent, "read_pods", return_value=owners()), \
            patch.object(agent, "post", side_effect=sent.append):
        sample()
        sample()
        assert len(sent) == 1, sent
        peer = sent[0]["peers"]
        assert peer == [dict(source="checkoutservice", source_pod_uid="fixture-checkout",
                             source_ip=SRC, source_port=41101, destination_ip=DEST, destination_port=PORT,
                             bytes_received=29, bytes_sent=13)], sent
        with socket.create_connection((DEST, 50052), timeout=3) as trigger:
            assert trigger.recv(1) == b"1"
        sample()
        assert len(sent) == 2 and len(sent[1]["peers"]) == 1, sent
        assert sent[1]["peers"][0]["bytes_received"] == 33 and sent[1]["peers"][0]["bytes_sent"] == 13, sent
        print(json.dumps(sent))
        print("Four receiver connections; 1 valid peer, 0 idle repeats, 1 counter increase.")


if __name__ == "__main__":
    if sys.argv[1:] == ["fixture"]:
        fixture()
    elif sys.argv[1:] == ["observe"]:
        verify_live()
    else:
        unittest.main()
