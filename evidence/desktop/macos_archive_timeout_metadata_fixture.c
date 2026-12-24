/* Disposable signed metadata rendezvous, NOT the archive writer. No file
 * publication, user body or pathname open. Both compile modes are tests only. */
#ifndef PA_ARCHIVE_TIMEOUT_METADATA_FIXTURE
#error "source-only archive timeout metadata fixture required"
#endif
#if defined(__APPLE__)
#include "macos_archive_custody.h"
#elif defined(__linux__) && defined(PA_ARCHIVE_TIMEOUT_PORTABLE_CONTROL)
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/resource.h>
#include <fcntl.h>
#include <limits.h>
#include <unistd.h>
#include <string.h>
#else
#error "unsupported fixture host"
#endif
#include <stdio.h>
#include <sys/socket.h>

static const char blob[] = "PA-METADATA-ONLY-fixture-v1";

static int read_exact(int fd, void *out, size_t n) {
    unsigned char *p=out;
    const size_t original=n;
    while (n) {
        ssize_t got=read(fd,p,n);
        if (got==0 && n==original) return 1; /* EOF before any frame byte */
        if (got<=0) return -1;
        p+=got; n-=(size_t)got;
    }
    return 0;
}
static int marker(char event) { return write(0,&event,1)==1 ? 0 : -1; }

#if !defined(__APPLE__)
static int private_dir(struct stat *s) {
    return S_ISDIR(s->st_mode) && s->st_ino && s->st_uid==geteuid() &&
           (s->st_mode&07777)==0700;
}
/* Linux control ONLY: actual directory identity, not Darwin ACL/APFS policy,
 * signing, or a replacement for the hosted native check. */
static int portable_scope(int anchor, int selected, const char *expected) {
    struct stat a,s,n;
    char fdname[64], path[PATH_MAX];
    if (fstat(anchor,&a) || fstat(selected,&s) || !private_dir(&a) || !private_dir(&s) ||
        a.st_dev!=s.st_dev || a.st_ino==s.st_ino ||
        fstatat(anchor,"archives",&n,AT_SYMLINK_NOFOLLOW) || !private_dir(&n) ||
        s.st_dev!=n.st_dev || s.st_ino!=n.st_ino ||
        snprintf(fdname,sizeof(fdname),"/proc/self/fd/%d",anchor)<1) return -1;
    ssize_t length=readlink(fdname,path,sizeof(path));
    return length>0 && (size_t)length==strlen(expected) &&
           !memcmp(path,expected,(size_t)length) ? 0 : -1;
}
#endif

int main(int argc, char **argv) {
    (void)argv;
    struct sockaddr_storage peer;
    socklen_t peer_len=sizeof(peer);
    int kind=0; socklen_t kind_len=sizeof(kind);
    struct rlimit no_core={0,0};
    if (argc!=1 || !getuid() || getuid()!=geteuid() || getgid()!=getegid() ||
        setrlimit(RLIMIT_CORE,&no_core) || getpeername(0,(struct sockaddr *)&peer,&peer_len) ||
        peer.ss_family!=AF_UNIX || getsockopt(0,SOL_SOCKET,SO_TYPE,&kind,&kind_len) ||
        kind!=SOCK_STREAM) return 50;
#if defined(__APPLE__)
    if (!pa_custody_policy() && pa_custody_start_policy()) return 50;
#endif
    if (marker('M')) return 50;
    char event;
    struct iovec iov={.iov_base=&event,.iov_len=1};
    union { struct cmsghdr align; unsigned char bytes[CMSG_SPACE(2*sizeof(int))]; } control;
    struct msghdr message={0};
    message.msg_iov=&iov; message.msg_iovlen=1;
    message.msg_control=control.bytes; message.msg_controllen=sizeof(control.bytes);
    ssize_t received=recvmsg(0,&message,0);
    /* Separate actual clean EOF with no capabilities from malformed/partial
     * rights. These exit codes are only this synthetic rendezvous protocol. */
    if (received==0 && message.msg_controllen==0 && !(message.msg_flags&(MSG_TRUNC|MSG_CTRUNC)))
        return 55;
    if (received!=1 || event!='D' || (message.msg_flags&(MSG_TRUNC|MSG_CTRUNC)))
        return 51;
    struct cmsghdr *header=CMSG_FIRSTHDR(&message);
    if (!header || header->cmsg_level!=SOL_SOCKET || header->cmsg_type!=SCM_RIGHTS ||
        header->cmsg_len!=CMSG_LEN(2*sizeof(int)) || CMSG_NXTHDR(&message,header))
        return 51;
    int fds[2]; memcpy(fds,CMSG_DATA(header),sizeof(fds));
    if (fds[0]<3 || fds[1]<3 || fds[0]==fds[1] ||
        fcntl(fds[0],F_SETFD,FD_CLOEXEC) || fcntl(fds[1],F_SETFD,FD_CLOEXEC))
        return 51;
    int rc=51;
    unsigned char claim[10];
    char expected[PATH_MAX];
    int claim_read=read_exact(0,claim,sizeof(claim));
    if (claim_read==1) { rc=57; goto close_fds; } /* real rights, no claim bytes */
    if (claim_read || memcmp(claim,"PAANCHR1",8)) goto close_fds;
    const size_t n=((size_t)claim[8]<<8)|claim[9];
    if (!n || n>=sizeof(expected) || read_exact(0,expected,n) ||
        expected[0]!='/' || memchr(expected,0,n)) goto close_fds;
    expected[n]=0;
#if defined(__APPLE__)
    struct pa_archive_dir scope;
    if (pa_archive_dir_open(&scope,fds[0],fds[1],"archives")) goto close_fds;
#define CHECK_SCOPE() (strcmp(scope.anchor_location,expected) || pa_archive_dir_check(&scope))
#else
#define CHECK_SCOPE() portable_scope(fds[0],fds[1],expected)
#endif
    if (CHECK_SCOPE() || marker('A')) goto close_scope;
    rc=52;
    char body[sizeof(blob)-1];
    int body_read=read_exact(0,body,sizeof(body));
    if (body_read==1) { rc=56; goto close_scope; } /* A sent, no token bytes */
    if (body_read || memcmp(blob,body,sizeof(body)) ||
        CHECK_SCOPE() || marker('B')) goto close_scope;
    /* B proves the held directory scope and exact constant fixture body were
     * accepted. It is not publication/exit. Await an explicit test rendezvous;
     * the real writer protocol is different and never accepts this token. */
    rc=53;
    if (read_exact(0,&event,1) || event!='R') goto close_scope;
    rc=54;
    if (CHECK_SCOPE() || marker('C')) goto close_scope;
    rc=0;
close_scope:
#if defined(__APPLE__)
    pa_archive_dir_close(&scope);
#endif
#undef CHECK_SCOPE
close_fds:
    close(fds[0]); close(fds[1]);
    return rc;
}
