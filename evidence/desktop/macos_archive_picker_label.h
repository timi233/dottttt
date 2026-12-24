#ifndef PA_ARCHIVE_PICKER_LABEL_H
#define PA_ARCHIVE_PICKER_LABEL_H
#include <stddef.h>
/* Restrict this experimental review surface to unambiguous printable ASCII
 * and ordinary Chinese ideographs. A production UI needs a separate reviewed
 * Unicode display policy. For a path, separators are allowed; they are NOT
 * parsed into authority. Caller inputs must be bounded NUL-terminated strings. */
static inline int pa_picker_label(const char *s, size_t n, int path) {
    const unsigned char *p = (const unsigned char *)s;
    for (size_t i = 0; i < n;) {
        unsigned char a = p[i++];
        if ((a >= 'a' && a <= 'z') || (a >= 'A' && a <= 'Z') ||
            (a >= '0' && a <= '9') || a == '_' || a == '-' || a == '.' ||
            (path && (a == '/' || a == ' '))) continue;
        if (a < 0xe4 || a > 0xe9 || n - i < 2) return 0;
        unsigned char b = p[i++], c = p[i++];
        if ((b & 0xc0) != 0x80 || (c & 0xc0) != 0x80) return 0;
        unsigned cp = ((a & 15u) << 12) | ((b & 63u) << 6) | (c & 63u);
        if (cp < 0x4e00 || cp > 0x9fff) return 0;
    }
    return n != 0;
}
#endif
