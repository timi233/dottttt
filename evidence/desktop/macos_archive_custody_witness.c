/* Source-test driver only: read inherited descriptor metadata, never file contents. */
#include "macos_archive_custody.h"
#include <stdio.h>
#include <stdlib.h>
#include <errno.h>

static int fd_number(const char *s) {
    if (!s || *s < '0' || *s > '9') return -1;
    char *end; errno = 0;
    long n = strtol(s,&end,10);
    return !*end && !errno && n >= 3 && n <= INT_MAX ? (int)n : -1;
}
/* Independent of candidate functions. No filesystem inputs or inheritance.
 * Only a precise OS refusal on a valid stock-SDK request is a platform NO-GO;
 * unexpected errno, nonstandard return or a successful but wrong readback fails. */
static int unavailable_or_error(int rc, int why) {
    if (rc == -1 && (why == EPERM || why == ENOTSUP || why == ENOSYS)) {
        puts("POLICY_UNAVAILABLE");
        return 77;
    }
    return 6;
}
static int policy_probe(void) {
    static const int p[][3] = {
        {IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS,
         IOPOL_MATERIALIZE_DATALESS_FILES_OFF},
        {IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_THREAD,
         IOPOL_MATERIALIZE_DATALESS_FILES_OFF},
        {IOPOL_TYPE_VFS_TRIGGER_RESOLVE, IOPOL_SCOPE_PROCESS, IOPOL_VFS_TRIGGER_RESOLVE_OFF}
    };
    if (!geteuid() || getuid() != geteuid()) return 6;
    for (size_t i = 0; i < sizeof(p)/sizeof(*p); ++i) {
        errno = 0;
        int rc = setiopolicy_np(p[i][0],p[i][1],p[i][2]);
        if (rc != 0) return unavailable_or_error(rc,errno);
    }
    for (size_t i = 0; i < sizeof(p)/sizeof(*p); ++i) {
        errno = 0;
        int rc = getiopolicy_np(p[i][0],p[i][1]);
        if (rc != p[i][2]) return unavailable_or_error(rc,errno);
    }
    puts("POLICY_OK");
    return 0;
}
int main(int argc,char **argv) {
    if (argc == 2 && !strcmp(argv[1],"policy-probe")) return policy_probe();
    if (argc != 5 && argc != 7) return 5;
    struct pa_archive_dir d;
    int a = fd_number(argv[1]), b = fd_number(argv[2]);
    if (pa_archive_dir_open(&d,a,b,argv[3])) return 3;
    int rc = 5;
    if (argc == 7 && !strcmp(argv[4],"file")) {
        int links = !strcmp(argv[6],"0") ? 0 : !strcmp(argv[6],"1") ? 1 : -1;
        rc = pa_archive_file_check(&d,fd_number(argv[5]),links) ? 4 : 0;
    } else if (argc == 5 && !strcmp(argv[4],"pending")) {
        if (puts("READY") >= 0 && fflush(stdout) == 0 && getchar() == 'y')
            rc = pa_archive_dir_check(&d) ? 4 : 0;
    } else if (argc == 5 && !strcmp(argv[4],"check")) {
        rc = pa_archive_parent(&d) < 0 ? 4 : 0;
    }
    pa_archive_dir_close(&d);
    return rc;
}
