/* Uninstalled Darwin SDK candidate. Run only in a dedicated single-threaded
 * child: process/thread policy changes intentionally last until that child exits.
 * Two independently trusted directory descriptors are the authority boundary;
 * this does not authorize their original paths or create a file-picker broker.
 * No content I/O, file opening, publication, or SQLite descriptor handling.
 */
#ifndef PA_ARCHIVE_CUSTODY_H
#define PA_ARCHIVE_CUSTODY_H
#include <sys/types.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/attr.h>
#include <sys/resource.h>
#include <fcntl.h>
#include <stdint.h>
#include <unistd.h>
#include <string.h>
#include <limits.h>

#define PA_ARCHIVE_DEPTH 16
struct pa_archive_dir {
    int n, selected;
    pid_t pid;
    struct statfs volume;
    dev_t dev;
    struct { int fd; ino_t ino; char name[NAME_MAX + 1]; } chain[PA_ARCHIVE_DEPTH + 1];
    char anchor_location[PATH_MAX];
};

static inline int pa_custody_policy(void) {
    return getiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS)
               == IOPOL_MATERIALIZE_DATALESS_FILES_OFF &&
           getiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_THREAD)
               == IOPOL_MATERIALIZE_DATALESS_FILES_OFF &&
           getiopolicy_np(IOPOL_TYPE_VFS_TRIGGER_RESOLVE, IOPOL_SCOPE_PROCESS)
               == IOPOL_VFS_TRIGGER_RESOLVE_OFF;
}
static inline int pa_custody_start_policy(void) {
    if (setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS,
                       IOPOL_MATERIALIZE_DATALESS_FILES_OFF) ||
        setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_THREAD,
                       IOPOL_MATERIALIZE_DATALESS_FILES_OFF) ||
        setiopolicy_np(IOPOL_TYPE_VFS_TRIGGER_RESOLVE, IOPOL_SCOPE_PROCESS,
                       IOPOL_VFS_TRIGGER_RESOLVE_OFF)) return -1;
    return pa_custody_policy() ? 0 : -1;
}
/* Original proven directory probe: capability must be returned, valid and set. */
static inline int pa_custody_acl_volume(int fd) {
    struct attrlist req = {0};
    struct { uint32_t size; attribute_set_t attrs; vol_capabilities_attr_t caps; } result = {0};
    req.bitmapcount = ATTR_BIT_MAP_COUNT;
    req.commonattr = ATTR_CMN_RETURNED_ATTRS;
    req.volattr = ATTR_VOL_INFO | ATTR_VOL_CAPABILITIES;
    if (fgetattrlist(fd, &req, &result, sizeof(result), FSOPT_PACK_INVAL_ATTRS) ||
        result.size != sizeof(result) || !(result.attrs.volattr & ATTR_VOL_CAPABILITIES)) return 0;
    return (result.caps.valid[VOL_CAPABILITIES_INTERFACES] &
            result.caps.capabilities[VOL_CAPABILITIES_INTERFACES] & VOL_CAP_INT_EXTENDED_SECURITY) != 0;
}
static inline int pa_custody_same(const struct stat *a, const struct stat *b) {
    return a->st_ino && a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}
/* links=-1: directory; 0/1: anonymous/single-link regular file. */
static inline int pa_custody_fd(const struct pa_archive_dir *d, int fd, int links, struct stat *out) {
    struct stat before, after; struct statfs volume;
    if (fd < 0 || fstat(fd, &before) || !before.st_ino || before.st_dev != d->dev ||
        before.st_uid != geteuid() || (before.st_flags & (SF_DATALESS | SF_FIRMLINK))) return -1;
    mode_t mode = before.st_mode & 07777;
    if (links == -1) {
        if (!S_ISDIR(before.st_mode) || mode != 0700) return -1;
    } else if ((links != 0 && links != 1) || !S_ISREG(before.st_mode) ||
               (mode != 0600 && mode != 0400) || before.st_nlink != (nlink_t)links) return -1;
    if (fstatfs(fd, &volume) || strcmp(volume.f_fstypename, "apfs") ||
        !(volume.f_flags & MNT_LOCAL) ||
        (volume.f_flags & (MNT_RDONLY | MNT_IGNORE_OWNERSHIP | MNT_AUTOMOUNTED)) ||
        memcmp(&volume.f_fsid, &d->volume.f_fsid, sizeof(volume.f_fsid)) ||
        !pa_custody_acl_volume(fd)) return -1;
    filesec_t sec = filesec_init();
    if (!sec) return -1;
    uid_t owner = (uid_t)-1; mode_t secmode = 0; int present = -1;
    int ok = fstatx_np(fd, &after, sec) == 0 &&
             filesec_query_property(sec, FILESEC_ACL, &present) == 0 && present == 0 &&
             filesec_get_property(sec, FILESEC_OWNER, &owner) == 0 && owner == before.st_uid &&
             filesec_get_property(sec, FILESEC_MODE, &secmode) == 0 && secmode == before.st_mode &&
             pa_custody_same(&before,&after) && before.st_uid == after.st_uid &&
             before.st_mode == after.st_mode && before.st_flags == after.st_flags &&
             (links == -1 || before.st_nlink == after.st_nlink);
    filesec_free(sec);
    if (!ok) return -1;
    if (out) *out = after;
    return 0;
}
static inline void pa_archive_dir_close(struct pa_archive_dir *d) {
    if (!d) return;
    if (d->pid == getpid()) {
        if (d->selected >= 0) (void)close(d->selected);
        while (d->n > 0) (void)close(d->chain[--d->n].fd);
    }
    d->selected = -1; d->n = 0; d->pid = 0;
}
static inline int pa_custody_check(struct pa_archive_dir const *d, int final) {
    struct stat held, named, expected;
    char path[PATH_MAX];
    if (!d || d->pid != getpid() || d->n < 1 || d->n > PA_ARCHIVE_DEPTH + 1 ||
        !geteuid() || geteuid() != getuid() || !pa_custody_policy()) return -1;
    if (fcntl(d->chain[0].fd, F_GETPATH, path) || strcmp(path,d->anchor_location)) return -1;
    for (int i = 0; i < d->n; ++i) {
        if (pa_custody_fd(d, d->chain[i].fd, -1, &held) || held.st_ino != d->chain[i].ino) return -1;
        if (i && (fstatat(d->chain[i-1].fd, d->chain[i].name, &named, AT_SYMLINK_NOFOLLOW) ||
                  !S_ISDIR(named.st_mode) || !pa_custody_same(&held, &named))) return -1;
    }
    return !final || (!pa_custody_fd(d, d->selected, -1, &expected) &&
                      pa_custody_same(&expected, &held)) ? 0 : -1;
}
static inline int pa_archive_dir_check(const struct pa_archive_dir *d) {
    return pa_custody_check(d, 1);
}
static inline int pa_archive_parent(const struct pa_archive_dir *d) {
    return !pa_archive_dir_check(d) ? d->chain[d->n-1].fd : -1;
}
static inline int pa_archive_file_check(const struct pa_archive_dir *d, int fd, int links) {
    return (links == 0 || links == 1) && !pa_archive_dir_check(d) ?
           pa_custody_fd(d, fd, links, NULL) : -1;
}
/* Initialize a fresh scope, then close it once. Scope depth and all reads of
 * caller-supplied component strings are bounded. "." is the only root shorthand. */
static inline int pa_archive_dir_open(struct pa_archive_dir *d, int anchor_fd, int selected_fd,
                                      const char *relative_directory) {
    if (!d) return -1;
    memset(d, 0, sizeof(*d)); d->selected = -1; d->pid = getpid();
    if (!geteuid() || getuid() != geteuid() || anchor_fd < 3 || selected_fd < 3 ||
        anchor_fd == selected_fd || !relative_directory || relative_directory[0] == '/' ||
        !*relative_directory || strnlen(relative_directory, PATH_MAX) >= PATH_MAX ||
        pa_custody_start_policy()) goto refuse;
    int root = fcntl(anchor_fd, F_DUPFD_CLOEXEC, 3);
    if (root < 0) goto refuse;
    d->chain[0].fd = root; d->n = 1;
    d->selected = fcntl(selected_fd, F_DUPFD_CLOEXEC, 3);
    struct stat initial;
    if (d->selected < 0 || fstat(root, &initial) || !S_ISDIR(initial.st_mode) ||
        fstatfs(root, &d->volume) || fcntl(root, F_GETPATH, d->anchor_location) ||
        d->anchor_location[0] != '/') goto refuse;
    d->dev = initial.st_dev; d->chain[0].ino = initial.st_ino;
    if (pa_custody_check(d, 0) || pa_custody_fd(d, d->selected, -1, NULL)) goto refuse;
    if (strcmp(relative_directory, ".")) {
        const char *p = relative_directory;
        for (;;) {
            const char *slash = strchr(p, '/');
            size_t n = slash ? (size_t)(slash - p) : strlen(p);
            if (!n || n > NAME_MAX || d->n > PA_ARCHIVE_DEPTH ||
                (n == 1 && p[0] == '.') || (n == 2 && !memcmp(p,"..",2))) goto refuse;
            for (size_t j = 0; j < n; ++j) {
                if ((unsigned char)p[j] < 32 || (unsigned char)p[j] == 127) goto refuse;
            }
            char *name = d->chain[d->n].name;
            memcpy(name,p,n); name[n] = 0;
            int fd = openat(d->chain[d->n-1].fd, name,
                            O_RDONLY | O_DIRECTORY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
            if (fd < 0) goto refuse;
            d->chain[d->n++].fd = fd;
            struct stat next;
            if (fstat(fd,&next)) goto refuse;
            d->chain[d->n-1].ino = next.st_ino;
            if (pa_custody_check(d, 0)) goto refuse;
            if (!slash) break;
            p = slash + 1;
        }
    }
    if (!pa_archive_dir_check(d)) return 0;
refuse:
    pa_archive_dir_close(d);
    return -1;
}
#endif
