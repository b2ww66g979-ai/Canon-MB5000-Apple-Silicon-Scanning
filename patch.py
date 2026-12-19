from pathlib import Path
p=Path('backend/pixma/pixma_bjnp.c')
s=p.read_text()
a=s.index('  gethostname (my_hostname',s.index('static int\nbjnp_open_tcp'))
b=s.index('  PDBG (bjnp_dbg\n        (LOG_CRIT, "bjnp_open_tcp: ERROR - Can not connect',a)
s=s[:a]+'''  /* Only retry a declined request. Never assume a zero session is usable. */
  for (int attempt=0; attempt<3; ++attempt)
    {
      device[devno].session_id = 0;
      bjnp_send_job_details (devno, "Mac", "Local user", "Flatbed or feeder scan");
      if (device[devno].session_id != 0) break;
      if (attempt < 2) usleep (800000);
    }
  if (!device[devno].session_id)
    {
      fprintf(stderr, "MB5000_NO_SESSION: The printer did not grant a scan session.\\n");
      return -1;
    }
  /* On Darwin connect() on a previously refused socket may return EISCONN.
     Always retry with a new descriptor, and close the granted job on failure. */
  while (connect_timeout > 0)
    {
      sock = socket (get_protocol_family (addr), SOCK_STREAM, 0);
      if (sock < 0) break;
      val=1;
      setsockopt (sock, SOL_SOCKET, SO_REUSEADDR, &val, sizeof (val));
      setsockopt (sock, IPPROTO_TCP, TCP_NODELAY, &val, sizeof (val));
      fcntl (sock, F_SETFD, FD_CLOEXEC);
      if (connect (sock, &(addr->addr), sa_size(addr)) == 0)
        {
          device[devno].tcp_socket = sock;
          return 0;
        }
      close (sock);
      usleep (BJNP_TCP_CONNECT_INTERVAL * BJNP_USLEEP_MS);
      connect_timeout -= BJNP_TCP_CONNECT_INTERVAL;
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
p.write_text(s)
