# Reproduce why NONE and POD pods fail with "Process spawn failed".
# Run on a QNX 8.0 target that has the container stack (pallet vm create):
#   ssh root@<target> sh < docs/evidence/repro-missing-jail.sh
# It restarts qrunc and qcmgr, but starts qcmgr with PATH=/proc/boot, a PATH
# without /system/bin where jail lives, exactly like an image without jail.
# Reboot the target afterwards to get the normal stack back.
set -x
which jail
slay -f qcmgr qrunc
sleep 2
qrunc -l "locations=stdout,verbosity=info" > /tmp/qrunc.log 2>&1 &
waitfor /dev/containers/qrunc 10
PATH=/proc/boot /system/bin/qcmgr -b qcmgrbr0 -i vtnet0 -l "locations=stdout,verbosity=info" > /tmp/qcmgr.log 2>&1 &
waitfor /dev/containers/qcmgr 10
echo '{"config":{"metadata":{"name":"repro-none"},"qnx":{"network_namespace":4}}}' > /tmp/none.json
echo '{"config":{"metadata":{"name":"repro-pod"},"qnx":{"network_namespace":0}}}' > /tmp/pod.json
echo '{"config":{"metadata":{"name":"repro-host"},"qnx":{"network_namespace":2}}}' > /tmp/host.json
qcmctl pod create -I /tmp/none.json
qcmctl pod create -I /tmp/pod.json
qcmctl pod create -I /tmp/host.json
qcmctl pod list
cat /tmp/qcmgr.log
qcmctl pod remove repro-host
rm /tmp/none.json /tmp/pod.json /tmp/host.json /tmp/qrunc.log /tmp/qcmgr.log
