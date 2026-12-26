"""Runs the document libraries in a Python process of their own.

A file that takes forever, needs more memory than there is, or crashes native
code then costs the agent one tool call. In the harness's own process it would
end the task.

`Reader.call()` runs in the harness. This file run as a program is the other
process: it reads pickled calls from its standard input and answers them.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import pickle
import struct
import sys
from typing import Any, BinaryIO, Callable

# longest that one call may take, in seconds
LIMIT_SEC = 240
# the process's own memory limit: the serve container has 4 GB for everything
MEMORY = 2_500_000_000
# above this much, it makes way for a fresh process after its answer
RENEW = 1_000_000_000
SIZE = struct.Struct("!Q")


class Reader:
  """Calls functions of importable modules in the second process."""

  def __init__(self):
    self.proc: asyncio.subprocess.Process | None = None
    self.loop: asyncio.AbstractEventLoop | None = None
    self.lock: asyncio.Lock | None = None

  async def call(self, fn: Callable[..., Any], *args: Any) -> Any:
    """Returns `fn(*args)`.

    Args:
      fn: A function at the top level of its module.
      *args: Its arguments, which can be pickled, like its result.

    Raises:
      ValueError: If it raised an exception, took too long, or did not survive.
      OSError: If the process cannot be started.
    """
    if self.loop is not asyncio.get_running_loop():
      self.loop, self.lock = asyncio.get_running_loop(), asyncio.Lock()
      old, self.proc = self.proc, None
      if old is not None and old.returncode is None:
        with contextlib.suppress(ProcessLookupError):
          old.kill()  # its pipes belong to a loop that has ended
    async with self.lock:
      if self.proc is None or self.proc.returncode is not None:
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, os.path.abspath(__file__),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            # as in harness.run_python()
            env={
                **os.environ,
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
            },
        )
      last = True
      try:
        good, value, last = await asyncio.wait_for(
            self.exchange((fn.__module__, fn.__name__, args)), LIMIT_SEC
        )
      except asyncio.TimeoutError:
        raise ValueError(
            f"it took more than {LIMIT_SEC} seconds and was stopped"
        ) from None
      except (asyncio.IncompleteReadError, ConnectionError) as exc:
        raise ValueError("the file crashed the program that reads it") from exc
      finally:
        if last:
          await self.stop()
    if not good:
      raise ValueError(value)
    return value

  async def exchange(self, call: tuple[Any, ...]) -> tuple[bool, Any, bool]:
    """Sends one call and returns (whether it worked, its result, the end)."""
    body = pickle.dumps(call)
    self.proc.stdin.write(SIZE.pack(len(body)))
    self.proc.stdin.write(body)
    await self.proc.stdin.drain()
    size = SIZE.unpack(await self.proc.stdout.readexactly(SIZE.size))[0]
    return pickle.loads(await self.proc.stdout.readexactly(size))

  async def close(self) -> None:
    """Ends the process, unless a call is using it."""
    if self.loop is asyncio.get_running_loop() and not self.lock.locked():
      await self.stop()

  async def stop(self) -> None:
    """Ends the process; the next call starts another."""
    proc, self.proc = self.proc, None
    if proc is not None and proc.returncode is None:
      with contextlib.suppress(ProcessLookupError):
        proc.kill()
      await proc.wait()


def serve(source: BinaryIO, sink: BinaryIO) -> None:
  """Answers calls until the harness closes the pipe."""
  import resource  # pylint: disable=g-import-not-at-top

  unit = 1024
  if sys.platform == "linux":
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
  else:
    unit = 1  # macOS counts bytes
  last = False
  while not last and len(head := source.read(SIZE.size)) == SIZE.size:
    try:
      module, name, args = pickle.loads(source.read(SIZE.unpack(head)[0]))
      answer = (True, getattr(importlib.import_module(module), name)(*args))
    # document libraries raise many types on a corrupt or misnamed file
    except BaseException as exc:  # pylint: disable=broad-exception-caught
      answer = (False, f"{type(exc).__name__}: {exc}"[:500])
    args = None
    used = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit
    last = used > RENEW
    try:
      body = pickle.dumps((*answer, last))
    except Exception as exc:  # pylint: disable=broad-exception-caught
      body = pickle.dumps((False, f"{type(exc).__name__}: {exc}"[:500], last))
    sink.write(SIZE.pack(len(body)))
    sink.write(body)
    sink.flush()


if __name__ == "__main__":
  # what a library prints must not end up among the answers
  answers = os.fdopen(os.dup(1), "wb")
  os.dup2(2, 1)
  serve(sys.stdin.buffer, answers)
