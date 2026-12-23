/*
 * Disposable macOS evidence only. This binary is NOT shipped or called by
 * the desktop app. No archive argument, file read, file write or publication.
 * Only two inherited FDs and two fixed, fixture-relative directory names.
 * Compile with the runner's native SDK so statfs/filesec ABI is never guessed.
 */
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/mount.h>
#include <sys/attr.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <errno.h>

enum { OK = 0, ARG = 2, IDENTITY = 3, DIR = 4, MOUNT = 5, ACL = 6 };

static int inherited_fd(const char *s) {
    char *end = NULL;
    errno = 0;
    long n = strtol(s, &end, 10);
    return s[0] >= '0' && s[0] <= '9' && end && !*end &&
           !errno && n >= 3 && n <= INT_MAX ? (int)n : -1;
}
static int same(const struct stat *a, const struct stat *b) {
    return a->st_ino && a->st_ino == b->st_ino && a->st_dev == b->st_dev;
}
static int same_name(int parent, const char *name, int held) {
    struct stat named, pinned;
    return fstat(held, &pinned) == 0 &&
           fstatat(parent, name, &named, AT_SYMLINK_NOFOLLOW) == 0 &&
           S_ISDIR(named.st_mode) && same(&pinned, &named);
}
static int has_acl_volume_capability(int fd) {
    struct attrlist attrs = {0};
    struct {
        uint32_t length;
        attribute_set_t returned;
        vol_capabilities_attr_t caps;
    } out = {0};
    attrs.bitmapcount = ATTR_BIT_MAP_COUNT;
    attrs.commonattr = ATTR_CMN_RETURNED_ATTRS;
    attrs.volattr = ATTR_VOL_INFO | ATTR_VOL_CAPABILITIES;
    if (fgetattrlist(fd, &attrs, &out, sizeof(out), FSOPT_PACK_INVAL_ATTRS) ||
        out.length != sizeof(out) ||
        !(out.returned.volattr & ATTR_VOL_CAPABILITIES)) return 0;
    return (out.caps.valid[VOL_CAPABILITIES_INTERFACES] &
            out.caps.capabilities[VOL_CAPABILITIES_INTERFACES] &
            VOL_CAP_INT_EXTENDED_SECURITY) != 0;
}
static int check_dir(int fd, const struct statfs *anchor) {
    struct statfs vol;
    struct stat held, sb;
    int present = -1;
    if (fstat(fd, &held) || !S_ISDIR(held.st_mode) || !held.st_ino ||
        held.st_uid != geteuid() || (held.st_mode & 07777) != 0700)
        return DIR;
    if (fstatfs(fd, &vol) || strcmp(vol.f_fstypename, "apfs") ||
        !(vol.f_flags & MNT_LOCAL) ||
        (vol.f_flags & (MNT_IGNORE_OWNERSHIP | MNT_AUTOMOUNTED | MNT_RDONLY)) ||
        memcmp(&vol.f_fsid, &anchor->f_fsid, sizeof(vol.f_fsid)) ||
        !has_acl_volume_capability(fd))
        return MOUNT;
    /* Always use a new filesec object and a successful query. Never interpret
       acl_get_fd() returning NULL (which can mean failure) as 'no grants'.
       Strict by design: even an explicit empty/deny-only ACL is not accepted.
       This only checks the current snapshot of a synthetic APFS directory. */
    filesec_t sec = filesec_init();
    if (!sec) return ACL;
    int rc = fstatx_np(fd, &sb, sec);
    int qr = rc ? -1 : filesec_query_property(sec, FILESEC_ACL, &present);
    uid_t owner = (uid_t)-1;
    mode_t mode = 0;
    int complete = !rc && filesec_get_property(sec, FILESEC_OWNER, &owner) == 0 &&
                   filesec_get_property(sec, FILESEC_MODE, &mode) == 0 &&
                   owner == held.st_uid && mode == held.st_mode;
    filesec_free(sec);
    if (!complete || qr || present != 0) return ACL;
    return same(&held, &sb) && held.st_mode == sb.st_mode &&
           held.st_uid == sb.st_uid ? OK : IDENTITY;
}
int main(int argc, char **argv) {
    if (argc != 3 || geteuid() == 0 || geteuid() != getuid()) return ARG;
    int root = inherited_fd(argv[1]), expected = inherited_fd(argv[2]);
    int flags = O_RDONLY | O_NOFOLLOW | O_DIRECTORY | O_CLOEXEC | O_NONBLOCK;
    struct statfs anchor;
    struct stat now, old;
    if (root < 0 || expected < 0 || root == expected || fstatfs(root, &anchor))
        return ARG;
    int rc = check_dir(root, &anchor);
    if (rc) return rc;
    int mid = openat(root, "middle", flags);
    if (mid < 0) return IDENTITY;
    if ((rc = check_dir(mid, &anchor))) return rc;
    int leaf = openat(mid, "chosen", flags);
    if (leaf < 0 || fstat(expected, &old) || fstat(leaf, &now) ||
        !same(&old, &now)) return IDENTITY;
    if ((rc = check_dir(leaf, &anchor))) return rc;
    if (!same_name(root, "middle", mid) || !same_name(mid, "chosen", leaf))
        return IDENTITY;
    return OK; /* Current subtree metadata only; never a reusable authorization. */
}
