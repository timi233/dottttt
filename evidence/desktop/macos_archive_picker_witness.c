/* Hosted-fixture protocol only. No writer, archive bytes, or filesystem paths
 * opened here. A separate test controls affirmative and cancellation events. */
#include "macos_archive_picker_scope.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv) {
    if (argc != 6) return 64;
    char *end = NULL;
    errno = 0;
    long n = strtol(argv[1], &end, 10);
    if (errno || end == argv[1] || *end || n < 3 || n > INT_MAX) return 64;
    struct pa_picker_scope s;
    if (pa_picker_scope_prepare(&s, (int)n, argv[2], argv[3])) return 10;
    int rc = 16;
    if (pa_picker_scope_check(&s) == 0 || s.state != 1 ||
        strcmp(s.absolute,argv[2]) || strcmp(s.leaf,argv[3]) || strcmp(s.relative,"archives"))
        goto done;
    puts("REVIEW"); fflush(stdout);
    if (getchar() != 'y') { rc = 11; goto done; }
    if (pa_picker_scope_confirm(&s, argv[4], argv[5])) { rc = 12; goto done; }
    if (pa_picker_scope_check(&s)) goto done;
    puts("CONFIRMED"); fflush(stdout);
    int signal = getchar();
    if (signal == 'r') { /* one prior acknowledgement is not a second one */
        rc = pa_picker_scope_confirm(&s, argv[4], argv[5]) ? 13 : 16;
    } else if (signal == 'y') {
        rc = pa_picker_scope_check(&s) ? 14 : 0;
    }
done:
    pa_picker_scope_close(&s);
    if (!pa_picker_scope_check(&s)) return 16;
    return rc;
}
