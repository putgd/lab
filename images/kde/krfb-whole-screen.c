// krfb marks each changed part of the screen one pixel too small, and forgets a change when the next one follows fast.
// Its viewers then keep an old picture there. Loaded into krfb, this marks the whole screen at every change.
#define _GNU_SOURCE
#include <dlfcn.h>

void rfbMarkRectAsModified(void *screen, int x1, int y1, int x2, int y2)
{
    void (*mark)(void *, int, int, int, int) = dlsym(RTLD_NEXT, "rfbMarkRectAsModified");
    mark(screen, 0, 0, 32767, 32767);   // the library cuts this to the screen's size
}
