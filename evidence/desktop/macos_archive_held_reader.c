/*
 * UNINSTALLED, source-only, dedicated child for independently ALREADY HELD
 * synthetic read-only file authority. This is not a chooser or a pathname
 * reader. In particular a path returned by Aqua cannot authorize acquiring
 * argv[3]. No regular-file opens, no live app or SQLite handles, no writes to
 * selected file or directory, no restore, publication, network or ambient
 * product path. The caller must independently supply the selected capability,
 * exact identity, fixed workspace anchor, and exact protected DB identities.
 * At least one independently supplied exclusion is required; at most sixteen
 * exact identities are accepted. Their completeness remains a caller gate.
 * An arbitrary or previously reopened path does not establish this authority.
 *
 * No content on stdout until all input, APFS custody, identity, exact named
 * metadata, two bounded reads and final same-source checks succeed. The caller
 * accepts only an entire exact frame and clean actual process termination.
 */
#if !defined(PA_HELD_READER_SYNTHETIC) || PA_HELD_READER_SYNTHETIC != 1
#error "Unshipped synthetic held reader only; ordinary Mac archive reading is disabled"
#endif
#include "macos_archive_custody.h"
#include "macos_archive_picker_label.h"
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <stdlib.h>
#include <sys/resource.h>

enum { REFUSED = 12, LIMIT = 1024 * 1024, HEADER = 60, MAX_EXCLUDED = 16 };
struct excluded { uint64_t dev, ino; };

static int number(const char *s, uint64_t *out) {
    if (!s || s[0] < '1' || s[0] > '9' || strnlen(s, 21) > 20) return -1;
    for (const char *p = s; *p; ++p) if (*p < '0' || *p > '9') return -1;
    char *end = NULL;
    errno = 0;
    unsigned long long n = strtoull(s, &end, 10);
    if (errno || !end || *end || !n) return -1;
#if ULLONG_MAX > UINT64_MAX
    if (n > UINT64_MAX) return -1;
#endif
    *out = (uint64_t)n;
    return 0;
}

static int fd_number(const char *s) {
    uint64_t n;
    return number(s, &n) || n < 3 || n > INT_MAX ? -1 : (int)n;
}

static int read_exact(int fd, void *out, size_t size) {
    unsigned char *p = out;
    while (size) {
        ssize_t n = read(fd, p, size);
        if (n <= 0) return -1;
        p += n; size -= (size_t)n;
    }
    return 0;
}

static int write_exact(int fd, const unsigned char *p, size_t size) {
    while (size) {
        ssize_t n = write(fd, p, size);
        if (n <= 0) return -1;
        p += n; size -= (size_t)n;
    }
    return 0;
}

static void put(unsigned char *p, uint64_t value, size_t size) {
    while (size) {
        p[--size] = (unsigned char)(value & 255);
        value >>= 8;
    }
}

static int same_stamp(const struct stat *a, const struct stat *b) {
    return pa_custody_same(a,b) && a->st_gen == b->st_gen && a->st_uid == b->st_uid &&
        a->st_gid == b->st_gid && a->st_mode == b->st_mode && a->st_nlink == b->st_nlink &&
        a->st_flags == b->st_flags && a->st_size == b->st_size &&
        a->st_ctimespec.tv_sec == b->st_ctimespec.tv_sec &&
        a->st_ctimespec.tv_nsec == b->st_ctimespec.tv_nsec &&
        a->st_mtimespec.tv_sec == b->st_mtimespec.tv_sec &&
        a->st_mtimespec.tv_nsec == b->st_mtimespec.tv_nsec;
}

static int exact_id(const struct stat *s, uint64_t dev, uint64_t ino) {
    return (uint64_t)s->st_dev == dev && (uint64_t)s->st_ino == ino;
}

static int held_path(int fd, char path[PATH_MAX]) {
    return fcntl(fd, F_GETPATH, path);
}

static int readonly_fd(int fd) {
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || (flags & O_ACCMODE) != O_RDONLY || (flags & O_APPEND)) return 0;
#ifdef O_EVTONLY
    if (flags & O_EVTONLY) return 0;
#endif
    return 1;
}

static int safe_anchor(const char *name, size_t n) {
    if (n < 2 || name[0] != '/' || name[n-1] == '/' || !pa_picker_label(name,n,1)) return 0;
    const char *p = name + 1;
    for (;;) {
        const char *slash = strchr(p,'/');
        size_t len = slash ? (size_t)(slash-p) : strlen(p);
        if (!len || len > NAME_MAX || (len==1 && p[0]=='.') ||
            (len==2 && !memcmp(p,"..",2))) return 0;
        if (!slash) return 1;
        p = slash+1;
    }
}

static int safe_leaf(const char *name, size_t n) {
    return n > 5 && n <= NAME_MAX && name[0] != '.' &&
        !memcmp(name+n-5, ".json", 5) && pa_picker_label(name,n,0);
}

/* Original path is an independently asserted directory lease label, not
 * reopened. Only fixed literal directory "archives" is opened with O_DIRECTORY
 * by the existing custody implementation. The leaf is metadata lookup only. */
static int exact_source(struct pa_archive_dir *d, int source, const char *anchor,
                        const char *leaf, const char *expected_path,
                        uint64_t dev, uint64_t ino, const struct excluded *blocked, size_t count,
                        struct stat *stamp) {
    struct stat held, named;
    char path[PATH_MAX];
    int parent = pa_archive_parent(d);
    if (parent < 0 || strcmp(d->anchor_location,anchor) || !readonly_fd(source) ||
        pa_custody_fd(d,source,1,&held) || !exact_id(&held,dev,ino) ||
        held.st_size < 1 || held.st_size > LIMIT ||
        held_path(source,path) || strcmp(path,expected_path) ||
        fstatat(parent,leaf,&named,AT_SYMLINK_NOFOLLOW) || !same_stamp(&held,&named) ||
        pa_archive_dir_check(d)) return -1;
    for (size_t i=0; i<count; ++i) if (exact_id(&held,blocked[i].dev,blocked[i].ino)) return -1;
    *stamp = held;
    return 0;
}

static int read_fixed(int fd, unsigned char *out, size_t size, int compare) {
    unsigned char chunk[8192], extra;
    size_t done = 0;
    while (done < size) {
        size_t want = size-done;
        if (want > sizeof(chunk)) want = sizeof(chunk);
        ssize_t n = pread(fd,chunk,want,(off_t)done);
        if (n <= 0) return -1;
        if (compare) {
            if (memcmp(chunk,out+done,(size_t)n)) return -1;
        } else memcpy(out+done,chunk,(size_t)n);
        done += (size_t)n;
    }
    return pread(fd,&extra,1,(off_t)size) == 0 ? 0 : -1;
}

int main(int argc, char **argv) {
    if (argc < 8 || argc > 6 + 2*MAX_EXCLUDED || (argc-6)%2 ||
        !geteuid() || getuid() != geteuid() || getgid() != getegid()) return REFUSED;
    struct rlimit no_core = {0,0};
    if (setrlimit(RLIMIT_CORE,&no_core)) return REFUSED;
    alarm(10); /* fixture parent also waits/reaps; no retry */
    int a = fd_number(argv[1]), b = fd_number(argv[2]), source = fd_number(argv[3]);
    uint64_t dev, ino;
    if (a < 0 || b < 0 || source < 0 || a == b || a == source || b == source ||
        number(argv[4],&dev) || number(argv[5],&ino) || !readonly_fd(source)) return REFUSED;
    struct excluded blocked[MAX_EXCLUDED];
    size_t count = (size_t)(argc-6)/2;
    for (size_t i=0; i<count; ++i) {
        if (number(argv[6+2*i],&blocked[i].dev) || number(argv[7+2*i],&blocked[i].ino) ||
            (dev == blocked[i].dev && ino == blocked[i].ino)) return REFUSED;
        for (size_t j=0; j<i; ++j)
            if (blocked[j].dev == blocked[i].dev && blocked[j].ino == blocked[i].ino) return REFUSED;
    }

    unsigned char header[12], extra;
    char anchor[PATH_MAX], leaf[NAME_MAX+1], path[PATH_MAX];
    if (read_exact(STDIN_FILENO,header,sizeof(header)) || memcmp(header,"PAHSEL1\0",8)) return REFUSED;
    size_t na = ((size_t)header[8]<<8)|header[9], nl = ((size_t)header[10]<<8)|header[11];
    static const char archives[] = "/archives/";
    if (!na || na >= sizeof(anchor) || !nl || nl >= sizeof(leaf) ||
        na + sizeof(archives)-1 + nl >= sizeof(path) ||
        read_exact(STDIN_FILENO,anchor,na) || read_exact(STDIN_FILENO,leaf,nl) ||
        memchr(anchor,0,na) || memchr(leaf,0,nl) || read(STDIN_FILENO,&extra,1) != 0) return REFUSED;
    anchor[na] = 0; leaf[nl] = 0;
    if (!safe_anchor(anchor,na) || !safe_leaf(leaf,nl)) return REFUSED;
    memcpy(path,anchor,na);
    memcpy(path+na,archives,sizeof(archives)-1);
    memcpy(path+na+sizeof(archives)-1,leaf,nl+1);

    struct pa_archive_dir d;
    if (pa_archive_dir_open(&d,a,b,"archives")) return REFUSED;
    struct stat first, after;
    unsigned char *data = NULL;
    int rc = REFUSED;
    if (exact_source(&d,source,anchor,leaf,path,dev,ino,blocked,count,&first)) goto done;
    size_t size = (size_t)first.st_size;
    data = malloc(size);
    if (!data || read_fixed(source,data,size,0) ||
        exact_source(&d,source,anchor,leaf,path,dev,ino,blocked,count,&after) ||
        !same_stamp(&first,&after) || read_fixed(source,data,size,1) ||
        exact_source(&d,source,anchor,leaf,path,dev,ino,blocked,count,&after) ||
        !same_stamp(&first,&after)) goto done;

    unsigned char frame[HEADER];
    memcpy(frame,"PAHREAD1",8); put(frame+8,dev,8); put(frame+16,ino,8); put(frame+24,size,4);
    if (!CC_SHA256(data,(CC_LONG)size,frame+28)) goto done;
    /* Last custody check before any materialized bytes cross this boundary.
     * Capture is not a live file grant or a claim of resistance to hostile
     * same-owner unobserved ABA. The frame itself will be digest/codec checked. */
    if (exact_source(&d,source,anchor,leaf,path,dev,ino,blocked,count,&after) ||
        !same_stamp(&first,&after)) goto done;
    if (!write_exact(STDOUT_FILENO,frame,sizeof(frame)) && !write_exact(STDOUT_FILENO,data,size)) rc = 0;
done:
    free(data);
    pa_archive_dir_close(&d);
    return rc;
}
