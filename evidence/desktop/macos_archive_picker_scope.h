/* UNINSTALLED; Darwin SDK, in a dedicated non-root single-threaded child.
 * The caller supplies a separately proven private workspace directory FD, not
 * a path obtained from a picker. No user-supplied path is ever opened. Only
 * its already-existing literal "archives" DIRECTORY is eligible. A panel's
 * return value is a display hint, not historical proof of what was clicked.
 * The caller must present the independently resolved path AND leaf for fresh
 * affirmative confirmation while this lease stays open. Never use for read.
 * No payload, workspace file, directory creation, or publication here. */
#ifndef PA_ARCHIVE_PICKER_SCOPE_H
#define PA_ARCHIVE_PICKER_SCOPE_H
#include "macos_archive_custody.h"
#include "macos_archive_picker_label.h"

struct pa_picker_scope {
    struct pa_archive_dir held;
    int state; /* 0 closed, 1 review, 2 confirmed */
    char absolute[PATH_MAX], relative[sizeof("archives")], leaf[NAME_MAX + 1];
};

static inline void pa_picker_scope_close(struct pa_picker_scope *s) {
    if (!s) return;
    pa_archive_dir_close(&s->held);
    s->state = 0;
}
static inline int pa_picker_bound(const struct pa_picker_scope *s) {
    char path[PATH_MAX];
    return s && !pa_archive_dir_check(&s->held) &&
        !fcntl(s->held.selected, F_GETPATH, path) && !strcmp(path, s->absolute);
}
/* Only initialize a fresh/closed scope. Do not copy or transfer ownership. */
static inline int pa_picker_scope_prepare(struct pa_picker_scope *s, int anchor_fd,
                                          const char *hint, const char *leaf) {
    static const char suffix[] = "/archives";
    struct stat st;
    int target = -1;
    if (!s) return -1;
    memset(s, 0, sizeof(*s));
    s->held.selected = -1;
    if (!hint || !leaf || anchor_fd < 3 || !geteuid() || geteuid() != getuid() ||
        strnlen(hint, PATH_MAX) >= PATH_MAX || pa_custody_start_policy()) goto refuse;
    size_t leaf_n = strnlen(leaf, NAME_MAX + 1);
    if (leaf_n <= 5 || leaf_n > NAME_MAX || leaf[0] == '.' ||
        memcmp(leaf + leaf_n - 5, ".json", 5) || !pa_picker_label(leaf, leaf_n, 0)) goto refuse;
    /* Validate the *independent* workspace capability before looking up even
     * the fixed child. Never dup/close a caller-owned database descriptor. */
    if (fstat(anchor_fd, &st) || !S_ISDIR(st.st_mode)) goto refuse;
    s->held.dev = st.st_dev;
    if (fstatfs(anchor_fd, &s->held.volume) || pa_custody_fd(&s->held, anchor_fd, -1, NULL) ||
        fcntl(anchor_fd, F_GETPATH, s->absolute) || s->absolute[0] != '/') goto refuse;
    size_t n = strnlen(s->absolute, sizeof(s->absolute));
    if (n > sizeof(s->absolute) - sizeof(suffix) || !pa_picker_label(s->absolute, n, 1))
        goto refuse;
    memcpy(s->absolute + n, suffix, sizeof(suffix));
    if (strcmp(s->absolute, hint)) goto refuse;
    memcpy(s->relative, "archives", sizeof("archives"));
    memcpy(s->leaf, leaf, leaf_n + 1);
    target = openat(anchor_fd, "archives",
                    O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (target < 0 || pa_archive_dir_open(&s->held, anchor_fd, target, s->relative) ||
        !pa_picker_bound(s)) goto refuse;
    (void)close(target);
    s->state = 1;
    return 0;
refuse:
    if (target >= 0) (void)close(target);
    pa_picker_scope_close(s);
    return -1;
}
/* Consumed on discrepancy. Neither a picker callback nor an old answer is
 * a confirmation. The trusted caller is responsible for the affirmative UI. */
static inline int pa_picker_scope_confirm(struct pa_picker_scope *s, const char *absolute,
                                          const char *leaf) {
    if (!s || s->state != 1 || !absolute || !leaf || strnlen(absolute, PATH_MAX) >= PATH_MAX ||
        strnlen(leaf, NAME_MAX + 1) > NAME_MAX || strcmp(absolute, s->absolute) ||
        strcmp(leaf, s->leaf) || !pa_picker_bound(s)) {
        pa_picker_scope_close(s);
        return -1;
    }
    s->state = 2;
    return 0;
}
static inline int pa_picker_scope_check(struct pa_picker_scope *s) {
    if (!s || s->state != 2) return -1;
    if (pa_picker_bound(s)) return 0;
    pa_picker_scope_close(s);
    return -1;
}
#endif
