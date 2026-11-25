#!/bin/sh
# Executed in the disposable kind node. The caller has verified the checkout Pod
# UID, CRI sandbox, network namespace inode and payment Service address.
set -eu
netns=$1
payment_ip=$2
inode=$3
profile=${4:-e3}
case "$profile" in
    e3) set -- delay 350ms ;;
    e4)
        # Match the local kind node hosting the verified checkout sandbox.
        test "$(hostname)" = "${5:?expected verified kind node name}"
        set -- loss 100% ;;
    *) exit 22 ;;
esac
queue() { tc -n "$netns" "$@"; }
test "$(stat -Lc %i "/var/run/netns/$netns")" = "$inode"
original=$(queue qdisc show dev eth0)
case "$original" in "qdisc noqueue 0: root"*) ;; *) exit 21 ;; esac
test -z "$(queue filter show dev eth0 root)"
owned=0
restore() {
    if [ "$owned" = 1 ] && [ "$(stat -Lc %i "/var/run/netns/$netns")" = "$inode" ]; then
        case "$(queue qdisc show dev eth0)" in
            *"qdisc prio 7e30: root"*) queue qdisc del dev eth0 root handle 7e30: ;;
        esac
    fi
}
trap restore EXIT
trap 'exit 1' HUP INT TERM
queue qdisc add dev eth0 root handle 7e30: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
owned=1
# Use separate delay queues to count TCP SYNs and subsequent packets.
queue qdisc add dev eth0 parent 7e30:2 handle 7e31: netem "$@"
queue qdisc add dev eth0 parent 7e30:3 handle 7e32: netem "$@"
queue filter add dev eth0 parent 7e30: protocol ip pref 10 u32 \
    match u8 0x45 0xff at 0 match ip protocol 6 0xff match ip dst "$payment_ip/32" \
    match ip dport 50051 0xffff match u8 0x02 0x02 at 33 flowid 7e30:2
queue filter add dev eth0 parent 7e30: protocol ip pref 20 u32 \
    match ip protocol 6 0xff match ip dst "$payment_ip/32" match ip dport 50051 0xffff flowid 7e30:3
echo READY
# The node-local timer also expires when the experiment client disappears.
timeout 110s sh -c 'read -r end' || :
