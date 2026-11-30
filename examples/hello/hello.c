/*
 * hello: the smallest useful QNX 8.0 container program.
 *
 * It prints the OS it runs on and the user it runs as, so the output itself
 * shows that the image ran on QNX, inside the container, as the image user.
 */
#include <stdio.h>
#include <sys/utsname.h>
#include <unistd.h>

int main(void)
{
    struct utsname u;

    if (uname(&u) == -1) {
        perror("uname");
        return 1;
    }
    printf("Hello from a QNX container!\n");
    printf("  system  %s %s %s\n", u.sysname, u.release, u.machine);
    printf("  user    uid=%d gid=%d\n", (int)getuid(), (int)getgid());
    printf("  pid     %d\n", (int)getpid());
    return 0;
}
