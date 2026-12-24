/*
 * Private child of the unshipped Python verifier. Compile with the Apple SDK.
 * No paths to open from argv; two directory capabilities only. No progress
 * text, filenames or body on stdout/stderr. Child exit: 0 verified, 11
 * occupied, 12 refused before publication, 13 uncertain (no cleanup/retry).
 */
#include "macos_archive_custody.h"
#include <sys/clonefile.h>
#include <sys/resource.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { W_OKAY=0, W_EXISTS=11, W_REFUSE=12, W_UNKNOWN=13, LIMIT=1024*1024 };
static int number(const char *s) {
    if (*s < '0' || *s > '9') return -1;
    char *end = NULL; errno=0;
    long n=strtol(s,&end,10);
    return !errno && end && !*end && n >= 3 && n <= INT_MAX ? (int)n : -1;
}
static int all_read(int fd, void *ptr, size_t n) {
    unsigned char *p=ptr;
    while (n) {
        ssize_t k=read(fd,p,n);
        if (k <= 0) return -1;
        n-=(size_t)k; p+=k;
    }
    return 0;
}
static int all_write(int fd, const unsigned char *p, size_t n) {
    while (n) {
        ssize_t k=write(fd,p,n);
        if (k <= 0) return -1;
        n-=(size_t)k; p+=k;
    }
    return 0;
}
static int same_inode(const struct stat *a, const struct stat *b) {
    return a->st_ino && a->st_ino == b->st_ino && a->st_dev == b->st_dev;
}
static int same_stamp(const struct stat *a, const struct stat *b) {
    return same_inode(a,b) && a->st_gen == b->st_gen && a->st_uid == b->st_uid &&
           a->st_mode == b->st_mode && a->st_nlink == b->st_nlink && a->st_flags == b->st_flags &&
           a->st_size == b->st_size && a->st_ctimespec.tv_sec == b->st_ctimespec.tv_sec &&
           a->st_ctimespec.tv_nsec == b->st_ctimespec.tv_nsec &&
           a->st_mtimespec.tv_sec == b->st_mtimespec.tv_sec &&
           a->st_mtimespec.tv_nsec == b->st_mtimespec.tv_nsec;
}
static int bound_file(struct pa_archive_dir *d,int fd,int links,size_t size,struct stat *st) {
    return pa_archive_file_check(d,fd,links)==0 && fstat(fd,st)==0 &&
           (st->st_mode & 07777)==0600 && st->st_size==(off_t)size;
}
static int pread_matches(int fd,const unsigned char *payload,size_t size) {
    unsigned char chunk[8192]; size_t done=0;
    while (done<size) {
        size_t n=size-done; if (n>sizeof(chunk)) n=sizeof(chunk);
        ssize_t nr=pread(fd,chunk,n,(off_t)done);
        if (nr<=0 || memcmp(chunk,payload+done,(size_t)nr)) return 0;
        done+=(size_t)nr;
    }
    return pread(fd,chunk,1,(off_t)done)==0;
}
static int leaf_name(const char *s,size_t n) {
    if (n<=5 || s[0]=='.' || memcmp(s+n-5,".json",5)) return 0;
    for (size_t i=0;i<n;i++)
        if ((unsigned char)s[i]<32 || s[i]==127 || s[i]=='/' || s[i]==':' || s[i]=='\\') return 0;
    return 1;
}
/* Random O_EXCL name exists only while the stage has zero bytes. Failures do
 * not clean up unverified names. No named source contains any archive bytes. */
static int anonymous_stage(struct pa_archive_dir *d,int parent) {
    unsigned char random[24]; char name[16+sizeof(random)*2]; struct stat own, named;
    static const char digits[]="0123456789abcdef";
    const char prefix[]=".pa-empty-"; size_t k=sizeof(prefix)-1;
    memcpy(name,prefix,k); arc4random_buf(random,sizeof(random));
    for (size_t i=0;i<sizeof(random);i++) {
        name[k++]=digits[random[i]>>4]; name[k++]=digits[random[i]&15];
    }
    name[k]=0;
    int fd=openat(parent,name,O_RDWR|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC|O_NONBLOCK,0600);
    if (fd<0) return -1; /* no collision retry */
    if (!bound_file(d,fd,1,0,&own) || fstatat(parent,name,&named,AT_SYMLINK_NOFOLLOW) ||
        !same_stamp(&own,&named) || unlinkat(parent,name,0) || !bound_file(d,fd,0,0,&own)) {
        close(fd); return -1;
    }
    return fd;
}
static int publish(struct pa_archive_dir *d,const char *leaf,const unsigned char *data,size_t size) {
    int parent=pa_archive_parent(d), out=-1, stage=-1, rc=W_REFUSE;
    struct stat s,named,opened,final;
    if (parent<0) return W_REFUSE;
    if (!fstatat(parent,leaf,&named,AT_SYMLINK_NOFOLLOW)) return W_EXISTS;
    if (errno!=ENOENT || (stage=anonymous_stage(d,parent))<0) return W_REFUSE;
    if (all_write(stage,data,size) || fsync(stage) || !bound_file(d,stage,0,size,&s) ||
        !pread_matches(stage,data,size) || pa_archive_dir_check(d)) goto done;
    /* Exactly ONE kernel no-replace operation; no copy/rename fallback. Once
     * attempted, a strange or changed name must never be removed or claimed. */
    if (fclonefileat(stage,parent,leaf,0)) {
        const int err=errno;
        if (err==EEXIST) rc=W_EXISTS;
        else if (pa_archive_dir_check(d) || !fstatat(parent,leaf,&named,AT_SYMLINK_NOFOLLOW) ||
                 errno!=ENOENT) rc=W_UNKNOWN;
        goto done;
    }
    rc=W_UNKNOWN;
    if (pa_archive_dir_check(d) || fstatat(parent,leaf,&named,AT_SYMLINK_NOFOLLOW) ||
        !S_ISREG(named.st_mode) || same_inode(&s,&named) || named.st_size!=(off_t)size ||
        (named.st_mode&07777)!=0600 || named.st_uid!=geteuid() || named.st_nlink!=1) goto done;
    /* No live SQLite connection runs here. This private-directory candidate
     * checks the fd before reading; O_NOFOLLOW/O_NONBLOCK do not make the
     * named open atomically regular-file-only against a hostile same-UID
     * replacement. Do not enable it in an ordinary desktop on this evidence. */
    out=openat(parent,leaf,O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_NOCTTY|O_CLOEXEC);
    if (out<0 || !bound_file(d,out,1,size,&opened) || !same_stamp(&opened,&named) ||
        !pread_matches(out,data,size) || fsync(out) || fsync(parent) ||
        !bound_file(d,out,1,size,&final) ||
        !same_stamp(&opened,&final) || fstatat(parent,leaf,&named,AT_SYMLINK_NOFOLLOW) ||
        !same_stamp(&final,&named) || pa_archive_dir_check(d)) goto done;
    rc=W_OKAY;
done:
    if (out>=0 && close(out) && rc==W_OKAY) rc=W_UNKNOWN;
    if (close(stage) && rc==W_OKAY) rc=W_UNKNOWN;
    return rc;
}
/* Legacy private fixture may initialize its own directory scope. The reviewed
 * capability runner instead supplies the SAME held, fixed-location scope that
 * it checked before receiving any archive content. Never re-anchor that run. */
static int pa_archive_packet_run(int argc, char **argv, struct pa_archive_dir *prebound) {
    unsigned char header[16], extra;
    char relative[1024], leaf[256];
    if (argc!=3 || geteuid()==0 || getuid()!=geteuid() || getgid()!=getegid() ||
        all_read(STDIN_FILENO,header,sizeof(header)) || memcmp(header,"PAARCHW1",8)) return W_REFUSE;
    struct rlimit no_core={0,0};
    if (setrlimit(RLIMIT_CORE,&no_core)) return W_REFUSE;
    const size_t nd=((size_t)header[8]<<8)|header[9], nl=((size_t)header[10]<<8)|header[11];
    const size_t size=((size_t)header[12]<<24)|((size_t)header[13]<<16)|
                      ((size_t)header[14]<<8)|header[15];
    if (!nd || nd>=sizeof(relative) || !nl || nl>=sizeof(leaf) || !size || size>LIMIT ||
        all_read(STDIN_FILENO,relative,nd) || all_read(STDIN_FILENO,leaf,nl) ||
        memchr(relative,0,nd) || memchr(leaf,0,nl) || !leaf_name(leaf,nl)) return W_REFUSE;
    relative[nd]=0; leaf[nl]=0;
    struct pa_archive_dir owned, *d=prebound;
    if (d) {
        if (strcmp(relative,"archives") || pa_archive_dir_check(d)) return W_REFUSE;
    } else {
        d=&owned;
        if (pa_archive_dir_open(d,number(argv[1]),number(argv[2]),relative)) return W_REFUSE;
    }
    unsigned char *payload=malloc(size); int rc=W_REFUSE;
    /* Only the trusted parent codec authors this bounded, length-framed IPC.
     * It is never an authentication, restore, application or public CLI route. */
    if (payload && !all_read(STDIN_FILENO,payload,size) && read(STDIN_FILENO,&extra,1)==0)
        rc=publish(d,leaf,payload,size);
    free(payload);
    if (!prebound) pa_archive_dir_close(d);
    return rc;
}
int main(int argc, char **argv) {
    return pa_archive_packet_run(argc,argv,NULL);
}
