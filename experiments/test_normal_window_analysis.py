"""Synthetic boundary cases for the normal traffic evidence analysis."""
import unittest

from experiments.analyze_normal_window import coverage, gaps, heartbeat_coverage, iso, probe_report, resource_coverage


def availability(slot, seq, *, delay=.03, voted=1):
    return dict(service_id="frontend",sample_id=seq,agent_id="a",boot_id="b",seq=seq,
                source_id="payment-probe",observed_at=iso(slot*5+.01),received_at=iso(slot*5+.01+delay),
                slot=slot,voted=voted,probe_result="success",ready_endpoints=1)


class CoverageTests(unittest.TestCase):
    def test_distinct_slots_separate_from_stored_count_and_late_uploads(self):
        rows = [availability(0,1), availability(1,2), availability(1,3,voted=0),
                availability(3,4,delay=6), availability(4,5)]
        result = coverage(rows,5,20,5)
        self.assertEqual(result["stored_samples"],3)
        self.assertEqual(result["observed_slots"],2)
        self.assertEqual(result["missing_slot_starts"],[iso(10)])
        self.assertEqual(result["extra_samples_in_same_slot"],1)
        self.assertEqual(result["slots_without_vote"],1)
        self.assertEqual(result["samples_received_at_or_after_end"],1)

    def test_gap_clips_to_window_but_age_uses_last_prior_heartbeat(self):
        cases = [(-20,0,1),(3,1,0),(8,2,1),(15,3,1),(22,4,1),(25,5,1)]
        rows = [dict(agent_id="a",boot_id="b",seq=n,observed_at=iso(t-.1),received_at=iso(t),accepted=a)
                for t,n,a in cases]
        result = heartbeat_coverage(rows,0,25,5)
        self.assertEqual((result["received"],result["accepted"]), (4,3))
        receipt = result["accepted_receive_gaps"]
        self.assertEqual(receipt["max_silence_within_window_s"],8)
        self.assertEqual(receipt["max_age_within_window_s"],28)
        self.assertEqual(receipt["gaps_reaching_threshold"],[
            {"previous":iso(-20), "next":iso(8), "within_window_start":iso(0), "within_window_end":iso(8)}
        ])
        self.assertEqual(gaps([],0,30,20)["max_silence_within_window_s"],30)
        self.assertTrue(gaps([],0,30,20)["left_boundary_age_unknown"])
        self.assertEqual(gaps([0,20],0,20,20)["gaps_reaching_threshold"],[])

    def test_concurrent_request_comparison_preserves_missing_or_misaligned_data(self):
        services=["frontend","productcatalogservice"]
        rows=[]
        for n in range(4):
            t=n*10
            page=dict(started_at=iso(t+.1),finished_at=iso(t+.3),duration_ms=200,
                      ok=n!=1,body_verified=n!=1,http_status=500 if n==1 else 200)
            entries={s:dict(status="UP",sample_id=None,observed_at=None) for s in services}
            summary=dict(started_at=iso(t+.1),finished_at=iso(t+.2),generated_at=iso(t+(20 if n==3 else .15)),
                         http_status=200,counts={"UP":2},services=entries)
            rows.append(dict(tick=n,scheduled_at=iso(t),product=page,summary=None if n==2 else summary))
        result=probe_report(rows,0,50,10,services,[])
        self.assertEqual((result["scheduled"],result["requests"],result["comparable_pairs"]),(5,4,2))
        self.assertEqual((result["duration_ms_by_outcome"]["success"]["n"],
                          result["duration_ms_by_outcome"]["http_error"]["n"]), (3,1))
        self.assertEqual(result["excluded"],dict(missing_tick=1,summary_unavailable=1,outside_pairing_interval=1))
        self.assertEqual(result["by_service"]["frontend"],[dict(product="http_error",dashboard="UP",ticks=1),
                                                           dict(product="success",dashboard="UP",ticks=1)])
        self.assertEqual(result["missing_request_ticks"],[4])

    def test_absent_pod_row_is_different_from_null_counter_and_whole_snapshot_gap(self):
        headers = [dict(message_id=i, node_id="n", observed_at=iso(t), received_at=iso(t+.1))
                   for i,t in enumerate((1,6,11,21))]
        node = dict(scope="node", node_id="n", rows=[[i,0] for i in range(4)])
        pod = dict(scope="pod", node_id="n", pod_uid="p", service_id="frontend",
                   rows=[[1,0],[3,None]])
        result = resource_coverage(dict(snapshots=headers, fields=["cpu_cores"], streams=[node,pod]),
                                   0,25,5,["n"],["frontend"])
        self.assertEqual(result["nodes"]["n"]["snapshots"],4)
        self.assertEqual(result["nodes"]["n"]["max_silence_within_window_s"],10)
        pod_result, = result["services"]["frontend"]
        self.assertEqual(pod_result["rows"],2)
        self.assertEqual(pod_result["absent_snapshot_ids"],[2])
        self.assertEqual(pod_result["null_fields"],{"cpu_cores":1})
        stable = {("n","frontend","p"), ("n","cartservice","q")}
        revisited = resource_coverage(dict(snapshots=headers, fields=["cpu_cores"], streams=[node,pod]),
                                      0,25,5,["n"],["frontend","cartservice"], stable)
        self.assertEqual(revisited["services"]["frontend"][0]["absent_snapshot_ids"],[0,2])
        self.assertEqual(revisited["services"]["cartservice"][0]["absent_snapshot_ids"],[0,1,2,3])


if __name__ == "__main__":
    unittest.main()
