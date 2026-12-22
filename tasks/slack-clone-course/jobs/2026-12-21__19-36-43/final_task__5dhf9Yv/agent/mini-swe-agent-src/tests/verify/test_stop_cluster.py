import shutil
import subprocess
import sys
import time

import pytest

from minisweagent.verify import cluster

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("ss"), reason="needs Linux /proc and ss")

NODE = "import socket, sys, time\ns = socket.socket()\ns.bind(('127.0.0.1', int(sys.argv[1])))\ns.listen()\ntime.sleep(600)\n"
START = "#!/bin/sh\nwhile :; do python3 {node} 8000 || true; sleep 1; done\n"


def spawn(*cmd):
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def wait_for(condition, timeout=10.0):
    end = time.time() + timeout
    while not condition() and time.time() < end:
        time.sleep(0.1)
    return condition()


def test_stops_supervisor_loops_of_earlier_starts(tmp_path):
    """An agent restarted its cluster four times and only ever killed the node: three loops wait to take the port back."""
    (tmp_path / "node.py").write_text(NODE)
    (tmp_path / "start.sh").write_text(START.format(node=tmp_path / "node.py"))
    loops = [spawn("sh", str(tmp_path / "start.sh")) for _ in range(4)]
    bystander = spawn("sh", "-c", "sleep 300")
    try:
        assert wait_for(lambda: 8000 in cluster.listeners())
        assert cluster.stop_cluster()
        time.sleep(2.5)  # longer than a loop's `sleep 1` plus the start of a node
        assert cluster.listeners() == {}
        assert all(p.poll() is not None for p in loops)
        assert bystander.poll() is None
    finally:
        for p in [*loops, bystander]:
            subprocess.run(["pkill", "-9", "-s", str(p.pid)], check=False)


def test_plain_listener_and_free_ports(tmp_path):
    (tmp_path / "node.py").write_text(NODE)
    t0 = time.time()
    assert cluster.stop_cluster() and time.time() - t0 < 1  # nothing to stop: no waiting
    node = spawn("python3", str(tmp_path / "node.py"), "8001")
    assert wait_for(lambda: 8001 in cluster.listeners())
    assert cluster.stop_cluster() and node.wait(timeout=5) != 0 and cluster.listeners() == {}
