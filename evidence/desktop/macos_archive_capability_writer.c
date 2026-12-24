/* Build-time executable only. Neither a command-line importer nor a chooser.
 * The Foundation launcher limits actual executing code by CodeDirectoryHash.
 * stdin is a private full-duplex Unix socket; no filename or authority in argv.
 * Once directory rights arrive the existing isolated APFS writer owns all I/O. */
#define main pa_archive_packet_main
#include "macos_archive_writer.c"
#undef main
#include <stdio.h>
#include <sys/socket.h>

int main(int argc, char **argv) {
    (void)argv;
    struct sockaddr_storage peer;
    socklen_t peer_len = sizeof(peer);
    int kind = 0; socklen_t len = sizeof(kind);
    struct rlimit no_core = {0, 0};
    if (argc != 1 || !getuid() || geteuid() != getuid() || getgid() != getegid()
        || setrlimit(RLIMIT_CORE, &no_core) || getpeername(0, (struct sockaddr *)&peer, &peer_len)
        || peer.ss_family != AF_UNIX || getsockopt(0, SOL_SOCKET, SO_TYPE, &kind, &len)
        || kind != SOCK_STREAM || (!pa_custody_policy() && pa_custody_start_policy())) return W_REFUSE;
    if (all_write(0, (const unsigned char *)"M", 1)) return W_REFUSE;
    char marker;
    struct iovec iov = { .iov_base = &marker, .iov_len = 1 };
    union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(2 * sizeof(int))]; } control;
    struct msghdr msg = {0};
    msg.msg_iov = &iov; msg.msg_iovlen = 1;
    msg.msg_control = control.bytes; msg.msg_controllen = sizeof(control.bytes);
    if (recvmsg(0, &msg, 0) != 1 || marker != 'D' || (msg.msg_flags & (MSG_TRUNC | MSG_CTRUNC)))
        return W_REFUSE;
    struct cmsghdr *head = CMSG_FIRSTHDR(&msg);
    if (!head || head->cmsg_level != SOL_SOCKET || head->cmsg_type != SCM_RIGHTS ||
        head->cmsg_len != CMSG_LEN(2 * sizeof(int)) || CMSG_NXTHDR(&msg,head)) return W_REFUSE;
    int fds[2]; memcpy(fds, CMSG_DATA(head), sizeof(fds));
    char one[32], two[32]; char program[] = "export";
    if(fds[0] < 3 || fds[1] < 3 || fds[0] == fds[1] ||
       snprintf(one, sizeof(one), "%d", fds[0]) < 1 || snprintf(two, sizeof(two), "%d", fds[1]) < 1)
        return W_REFUSE;
    /* The shared codec can express other paths for older QA uses; this
     * capability endpoint admits only the direct, existing archives folder. */
    unsigned char prefix[24];
    if (recv(0,prefix,sizeof(prefix),MSG_PEEK|MSG_WAITALL) != (ssize_t)sizeof(prefix)
        || memcmp(prefix,"PAARCHW1",8) || prefix[8] != 0 || prefix[9] != 8
        || memcmp(prefix + 16,"archives",8)) return W_REFUSE;
    char *args[] = {program, one, two, NULL};
    int rc = pa_archive_packet_main(3, args);
    close(fds[0]); close(fds[1]); return rc;
}
