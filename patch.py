from pathlib import Path
p=Path('backend/pixma/pixma_bjnp.c')
s=p.read_text()
a=s.index('  gethostname (my_hostname',s.index('static int\nbjnp_open_tcp'))
b=s.index('  PDBG (bjnp_dbg\n        (LOG_CRIT, "bjnp_open_tcp: ERROR - Can not connect',a)
s=s[:a]+'''  /* Only retry a declined request. Never assume a zero session is usable. */
  int zero_grants = 0, invalid_replies = 0;
  for (int attempt=0; attempt<3; ++attempt)
    {
      device[devno].session_id = 0;
      const int reply = bjnp_send_job_details (devno, "Mac", "Local user", "Flatbed or feeder scan");
      if (reply == 0) ++zero_grants;
      if (reply == -2) ++invalid_replies;
      if (device[devno].session_id != 0) break;
      if (attempt < 2) usleep (800000);
    }
  if (!device[devno].session_id)
    {
      if (zero_grants)
        {
          bjnp_log_scan_event ("MB5000_NO_SESSION");
          fprintf(stderr, "MB5000_NO_SESSION: Printer returned session ID zero before TCP (%d of 3 attempts). Close other scan apps and check the printer panel for an active scan.\\n", zero_grants);
        }
      else if (invalid_replies)
        {
          bjnp_log_scan_event ("MB5000_UNEXPECTED_REPLY");
          fprintf(stderr, "MB5000_UNEXPECTED_REPLY: No recognized session grant before TCP (%d unexpected replies). Check the selected printer and try again.\\n", invalid_replies);
        }
      else
        {
          bjnp_log_scan_event ("MB5000_NO_REPLY");
          fprintf(stderr, "MB5000_NO_REPLY: No BJNP session reply before TCP. Check that the printer is awake and reachable.\\n");
        }
      return -1;
    }
  /* Budget all connection attempts from one monotonic deadline. */
  const int64_t started = bjnp_monotonic_ms ();
  const int64_t deadline = started < 0 ? -1 : started + connect_timeout;
  int transport_error = EIO;
  while (deadline >= 0)
    {
      const int64_t now = bjnp_monotonic_ms ();
      if (now < 0 || now >= deadline)
        {
          transport_error = now < 0 ? EIO : ETIMEDOUT;
          break;
        }
      sock = socket (get_protocol_family (addr), SOCK_STREAM, 0);
      if (sock < 0)
        {
          transport_error = errno;
          break;
        }
      val=1;
      setsockopt (sock, SOL_SOCKET, SO_REUSEADDR, &val, sizeof (val));
      setsockopt (sock, IPPROTO_TCP, TCP_NODELAY, &val, sizeof (val));
      fcntl (sock, F_SETFD, FD_CLOEXEC);
      if (bjnp_connect_by (sock, &(addr->addr), sa_size(addr), deadline) == 0)
        {
          device[devno].tcp_socket = sock;
          return 0;
        }
      transport_error = errno;
      close (sock);
      if (transport_error != ECONNREFUSED)
        break;
      /* Some devices briefly refuse TCP after granting the UDP session. */
      const int64_t after = bjnp_monotonic_ms ();
      if (after < 0 || after >= deadline)
        break;
      const int remaining = (int) (deadline - after);
      const int interval = BJNP_TCP_CONNECT_INTERVAL;
      poll (NULL, 0, remaining < interval ? remaining : interval);
    }
  if (transport_error == ETIMEDOUT)
    {
      bjnp_log_scan_event ("MB5000_TCP_TIMEOUT");
      fprintf(stderr, "MB5000_TCP_TIMEOUT: Printer granted a session, but its TCP connection did not open before the deadline.\\n");
    }
  else
    {
      bjnp_log_scan_event ("MB5000_TCP_CONNECT");
      fprintf(stderr, "MB5000_TCP_CONNECT: Printer granted a session, but TCP connection failed: %s.\\n", strerror (transport_error));
    }
  bjnp_finish_job (devno);
  device[devno].session_id = 0;
''' +s[b:]
s=s.replace('  char my_hostname[HOST_NAME_MAX];\n  char pid_str[64];\n','')
s=s.replace('  if (resp_len > 0)\n    {\n      PDBG (bjnp_dbg (LOG_DEBUG2, "bjnp_send_job_details:', '  if (resp_len >= (int)sizeof(struct BJNP_command) && !memcmp(resp_buf, "BJNP", 4) && (unsigned char)resp_buf[4] == BJNP_RES_SCAN && resp_buf[5] == CMD_UDP_JOB_DETAILS)\n    {\n      PDBG (bjnp_dbg (LOG_DEBUG2, "bjnp_send_job_details:')
s=s.replace("if (s[i] == '\\0')","if (!done && s[i] == '\\0')")
def replace_exact(old, new, count=1):
    global s
    if s.count(old) != count:
        raise ValueError(f"Expected {count} hits for {old!r}")
    s = s.replace(old, new)


# Configured BJNP timeout is milliseconds; timeval's remainder is microseconds.
for device_index, expected_count in (("dev_no", 1), ("devno", 2)):
    remainder = f"device[{device_index}].bjnp_ip_timeout %1000"
    replace_exact(f"timeout.tv_usec = {remainder};",
                  f"timeout.tv_usec = ({remainder}) * BJNP_USLEEP_MS;",
                  expected_count)

# No response exists until recv() runs. EINTR must not depend on stale bytes.
replace_exact("  struct BJNP_command *resp = (struct BJNP_command *) response;\n", "")
replace_exact("  struct BJNP_command *cmd = (struct BJNP_command *) command;\n", "")
replace_exact("&& (errno == EINTR) && (attempt++ < BJNP_MAX_SELECT_ATTEMPTS)\n"
              "             && resp-> seq_no != cmd->seq_no);",
              "&& (errno == EINTR) && (attempt++ < BJNP_MAX_SELECT_ATTEMPTS));")
replace_exact("      bjnp_finish_job (devno);\n      close (device[devno].tcp_socket);",
              "      bjnp_finish_job (devno);\n      device[devno].session_id = 0;\n"
              "      close (device[devno].tcp_socket);")
# The normal socket connect is blocking, so a firewall could exceed the
# retry budget. Wait for writability and read SO_ERROR before restoring flags.
replace_exact("#include <errno.h>\n", "#include <errno.h>\n#include <poll.h>\n#include <time.h>\n")
replace_exact("static int\nbjnp_open_tcp (int devno)", """#ifdef __APPLE__
#include <os/log.h>
#include <pthread.h>
static os_log_t bjnp_scan_log;
static pthread_once_t bjnp_scan_log_once = PTHREAD_ONCE_INIT;
static void bjnp_init_scan_log (void)
{
  bjnp_scan_log = os_log_create ("local.canon.mb5000.airscan", "scan-diagnostics");
}
#endif

static void bjnp_log_scan_event (const char *code)
{
#ifdef __APPLE__
  pthread_once (&bjnp_scan_log_once, bjnp_init_scan_log);
  os_log_error (bjnp_scan_log, "%{public}s", code);
#else
  (void) code;
#endif
}

/* begin bounded BJNP connector */
static int64_t
bjnp_monotonic_ms (void)
{
  struct timespec now;
  if (clock_gettime (CLOCK_MONOTONIC, &now) != 0)
    return -1;
  return (int64_t) now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static int
bjnp_connect_by (int fd, const struct sockaddr *address, socklen_t size,
                 int64_t deadline)
{
  const int flags = fcntl (fd, F_GETFL, 0);
  if (flags < 0 || fcntl (fd, F_SETFL, flags | O_NONBLOCK) < 0)
    return -1;
  if (connect (fd, address, size) < 0)
    {
      if (errno != EINPROGRESS && errno != EINTR)
        return -1;
      for (;;)
        {
          const int64_t now = bjnp_monotonic_ms ();
          if (now < 0 || now >= deadline)
            {
              errno = now < 0 ? EIO : ETIMEDOUT;
              return -1;
            }
          struct pollfd pending = { fd, POLLOUT, 0 };
          int result = poll (&pending, 1, (int) (deadline - now));
          if (result < 0 && errno == EINTR)
            continue;
          if (result <= 0)
            {
              if (result == 0)
                errno = ETIMEDOUT;
              return -1;
            }
          int status = 0;
          socklen_t length = sizeof (status);
          if (getsockopt (fd, SOL_SOCKET, SO_ERROR, &status, &length) != 0)
            return -1;
          if (status != 0)
            {
              errno = status;
              return -1;
            }
          break;
        }
    }
  return fcntl (fd, F_SETFL, flags);
}
/* end bounded BJNP connector */

static int
bjnp_open_tcp (int devno)""")

# A received zero session is different from silence or an unexpected reply.
replace_exact("static void\nbjnp_send_job_details (int devno", "static int\nbjnp_send_job_details (int devno")
replace_exact("      device[devno].session_id = ntohs (resp->session_id);\n    }\n}\n",
              "      device[devno].session_id = ntohs (resp->session_id);\n"
              "      return device[devno].session_id != 0;\n"
              "    }\n"
              "  return resp_len > 0 ? -2 : -1;\n}\n")
p.write_text(s)
