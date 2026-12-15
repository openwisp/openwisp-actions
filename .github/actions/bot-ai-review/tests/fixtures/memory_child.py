"""Test that the memory limit applies to a review's child processes.

The parent represents OpenCode and the child represents a tool it runs. The child
allocates the requested number of MiB and touches each page to use real memory.
After the child exits, the parent writes a marker. If the child exceeds the limit,
the kernel should kill both processes and the marker should not be written.
"""

import os
import sys
from pathlib import Path

pid = os.fork()
if pid == 0:
    memory = bytearray(int(sys.argv[1]) * 1024**2)
    for page in range(0, len(memory), 4096):
        memory[page] = 1
    os._exit(0)

_, status = os.waitpid(pid, 0)
Path(sys.argv[2]).touch()
sys.exit(os.waitstatus_to_exitcode(status))
