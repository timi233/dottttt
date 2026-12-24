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
    /* Versioned authorization envelope: the trusted caller supplies its
     * fixed workspace address before sending any chat bytes. No path lookup
     * from this string is ever performed. Bind the already held scope, and
     * carry it all the way from the preflight acknowledgement to readback. */
    unsigned char auth[10];
    char expected[PATH_MAX];
    if (all_read(0,auth,sizeof(auth)) || memcmp(auth,"PAANCHR1",8)) return W_REFUSE;
    size_t n=((size_t)auth[8]<<8)|auth[9];
    if (!n || n>=sizeof(expected) || all_read(0,expected,n) ||
        expected[0]!='/' || memchr(expected,0,n)) return W_REFUSE;
    expected[n]=0;
    struct pa_archive_dir bound;
    if (pa_archive_dir_open(&bound,fds[0],fds[1],"archives")) return W_REFUSE;
    int rc=W_REFUSE;
    if (strcmp(bound.anchor_location,expected) || pa_archive_dir_check(&bound) ||
        all_write(0,(const unsigned char *)"A",1)) goto done;

    /* No arbitrary relative directory can override the prebound scope. */
    char *args[] = {program, one, two, NULL};
    rc = pa_archive_packet_run(3,args,&bound);
done:
    pa_archive_dir_close(&bound);
    close(fds[0]); close(fds[1]); return rc;
}
