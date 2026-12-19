"""Compile the exact patched connector and test local and simulated transport.

Usage: python3 tests/check_bjnp_connect.py path/to/sane.tar.gz
"""
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

HEAD = r"""
#include <arpa/inet.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <stdint.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
"""
LOOPBACK = r"""
int main(void) {
  int listener = socket(AF_INET, SOCK_STREAM, 0);
  assert(listener >= 0);
  struct sockaddr_in addr = {0};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  socklen_t len = sizeof(addr);
  assert(bind(listener, (struct sockaddr*)&addr, len) == 0);
  assert(getsockname(listener, (struct sockaddr*)&addr, &len) == 0);
  assert(listen(listener, 1) == 0);
  int client = socket(AF_INET, SOCK_STREAM, 0);
  assert(client >= 0);
  const int flags = fcntl(client, F_GETFL, 0);
  assert(bjnp_connect_by(client, (struct sockaddr*)&addr, len,
                         bjnp_monotonic_ms() + 250) == 0);
  assert(fcntl(client, F_GETFL, 0) == flags);
  int accepted = accept(listener, NULL, NULL);
  assert(accepted >= 0); close(accepted);
  close(client);
  /* A bound non-listening socket ensures the port isn't reused by another process. */
  close(listener);
  listener = socket(AF_INET, SOCK_STREAM, 0);
  assert(listener >= 0);
  addr.sin_port = 0;
  assert(bind(listener, (struct sockaddr*)&addr, len) == 0);
  assert(getsockname(listener, (struct sockaddr*)&addr, &len) == 0);
  client = socket(AF_INET, SOCK_STREAM, 0);
  assert(client >= 0);
  const int64_t started = bjnp_monotonic_ms();
  assert(bjnp_connect_by(client, (struct sockaddr*)&addr, len, started + 250) == -1);
  assert(errno == ECONNREFUSED || errno == ETIMEDOUT);
  assert(bjnp_monotonic_ms() - started < 1000);
  close(client);
  close(listener);
  return 0;
}
"""
SIMULATED = r"""
static int elapsed, polls, next_event, pending_error;
static int test_clock(clockid_t clock, struct timespec *now) {
  (void)clock; now->tv_sec=0; now->tv_nsec=elapsed * 1000000; return 0;
}
static int test_fcntl(int fd, int operation, ...) { (void)fd; (void)operation; return 0; }
static int test_connect(int fd, const struct sockaddr *address, socklen_t len) {
  (void)fd; (void)address; (void)len; errno=EINPROGRESS; return -1;
}
static int test_poll(struct pollfd *p, nfds_t count, int budget) {
  assert(p && count==1 && p->events==POLLOUT);
  assert(budget==100-elapsed);
  ++polls;
  if (next_event == 1 && polls == 1) { elapsed+=30; errno=EINTR; return -1; }
  if (next_event == 2) return 1;
  elapsed+=budget;
  return 0;
}
static int test_so_error(int fd, int level, int option, void *value, socklen_t *len) {
  (void)fd; assert(level==SOL_SOCKET && option==SO_ERROR && *len==sizeof(int));
  *(int*)value=pending_error; return 0;
}
#define clock_gettime test_clock
#define fcntl test_fcntl
#define connect test_connect
#define poll test_poll
#define getsockopt test_so_error
"""
SIM_MAIN = r"""
int main(void) {
  assert(bjnp_connect_by(3,NULL,0,100)==-1 && errno==ETIMEDOUT);
  assert(elapsed==100 && polls==1);
  elapsed=0; polls=0; next_event=1;
  assert(bjnp_connect_by(3,NULL,0,100)==-1 && errno==ETIMEDOUT);
  assert(elapsed==100 && polls==2);
  elapsed=0; polls=0; next_event=2; pending_error=ECONNREFUSED;
  assert(bjnp_connect_by(3,NULL,0,100)==-1 && errno==ECONNREFUSED);
  assert(polls==1);
  elapsed=100; polls=0;
  assert(bjnp_connect_by(3,NULL,0,100)==-1 && errno==ETIMEDOUT);
  assert(polls==0);
  return 0;
}
"""


def main():
    patch = Path(__file__).resolve().parents[1] / "patch.py"
    with TemporaryDirectory(prefix="canon-connect-test-") as dirname:
        folder = Path(dirname)
        source = folder / "backend/pixma/pixma_bjnp.c"
        source.parent.mkdir(parents=True)
        with tarfile.open(sys.argv[1]) as archive:
            members = [m for m in archive.getmembers()
                       if m.name.endswith("/backend/pixma/pixma_bjnp.c") and m.isfile()]
            assert len(members) == 1
            source.write_bytes(archive.extractfile(members[0]).read())
        subprocess.run([sys.executable, str(patch)], cwd=folder, check=True, timeout=10)
        patched = source.read_text()
        helper = patched.split("/* begin bounded BJNP connector */")[1].split(
            "/* end bounded BJNP connector */")[0]
        for name, code in (("loopback", HEAD + helper + LOOPBACK),
                           ("simulated", HEAD + SIMULATED + helper + SIM_MAIN)):
            harness = folder / (name + ".c")
            harness.write_text(code)
            target = folder / name
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", str(harness), "-o",
                            str(target)], check=True, timeout=10)
            subprocess.run([str(target)], check=True, timeout=5)
            print(name, "passed")


if __name__ == "__main__":
    main()
