/* Experimental generation confirmation, enabled only by an explicit boot marker.
 * The v1 boot path never calls this helper. Selector replacement is atomic on
 * ext4; EFI generation files are immutable and must already be staged/verified.
 */
#include <sys/random.h>
#include <sys/ioctl.h>
#include <stdint.h>

#ifndef AB_CHECKPOINT
static int ab_checkpoint(int fd, uint32_t flags)
{
    /* Linux 6.8 UAPI: _IOW('f', 43, __u32). Zero flags checkpoint the
     * journal without discard/zeroout. GRUB cannot replay ext4's journal. */
    return ioctl(fd, _IOW('f', 43, uint32_t), &flags);
}
#define AB_CHECKPOINT(fd, flags) ab_checkpoint(fd, flags)
#endif

#ifndef AB_ROOT
#define AB_ROOT "/mnt/pv-system/boot/pantavisor"
#endif
#ifndef AB_MARKER
#define AB_MARKER "/etc/ventuno-generations-v2"
#endif
#ifndef AB_CMDLINE
#define AB_CMDLINE "/proc/cmdline"
#endif
#ifndef AB_HEALTH
#define AB_HEALTH "/ventuno-trial/health.status"
#endif
#ifndef AB_CLOCK
#define AB_CLOCK "/ventuno-trial/control/time-ready"
#endif

static int ab_text(const char *path, char *text, size_t size)
{
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    ssize_t n = read(fd, text, size - 1);
    close(fd);
    if (n <= 0 || (size_t)n >= size - 1) return -1;
    text[n] = 0;
    return 0;
}

static int ab_value(const char *text, const char *key, char *out, size_t size)
{
    size_t length = strlen(key);
    int found = 0;
    for (const char *line = text; *line; ) {
        const char *end = strchr(line, '\n');
        if (!end) end = line + strlen(line);
        if ((size_t)(end - line) > length && !strncmp(line, key, length) && line[length] == '=') {
            size_t n = (size_t)(end - line) - length - 1;
            if (found || n >= size) return -1;
            memcpy(out, line + length + 1, n); out[n] = 0; found = 1;
        }
        line = *end ? end + 1 : end;
    }
    return found ? 0 : -1;
}

static int ab_generation(const char *value)
{
    return strlen(value) == 32 && strspn(value, "0123456789abcdef") == 32;
}

static int ab_revision(const char *value)
{
    if (!strcmp(value, "0")) return 1;
    if (strncmp(value, "locals/", 7)) return 0;
    const char *name = value + 7;
    size_t n = strlen(name);
    return n >= 1 && n <= 64 &&
        strspn(name, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") == n &&
        strspn(name, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") >= 1;
}

static int ab_replace(int dir, const char *name, const char *body)
{
    /* Refuse unsupported filesystems before changing any boot record. */
    if (AB_CHECKPOINT(dir, 4)) return 2; /* EXT4_IOC_CHECKPOINT_FLAG_DRY_RUN */
    size_t length = strlen(body);
    if (length >= 1024) return 2;
    char data[1024], temporary[80];
    memset(data, '#', sizeof(data)); memcpy(data, body, length);
    unsigned long long nonce;
    if (getrandom(&nonce, sizeof(nonce), 0) != sizeof(nonce)) return 2;
    snprintf(temporary, sizeof(temporary), ".ab-state-%016llx.tmp", nonce);
    int fd = openat(dir, temporary, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) return 2;
    int rc = 2;
    if (write(fd, data, sizeof(data)) != sizeof(data) || fsync(fd)) goto out;
    if (close(fd)) { fd = -1; goto out; } fd = -1;
    if (renameat(dir, temporary, dir, name) || fsync(dir) || AB_CHECKPOINT(dir, 0)) goto out;
    rc = 0;
out:
    if (fd >= 0) close(fd);
    if (rc) unlinkat(dir, temporary, 0);
    return rc;
}

static int ab_confirm(void)
{
    if (access(AB_MARKER, F_OK)) return 2;
    int rc = 2, dir = -1, lock = -1, fd = -1;
    char env[1025], selected[96], revision[96], cmdline[8192];
    char schema[8], active[96], active_rev[96], pending[96], pending_rev[96], previous[96], previous_rev[96];
    dir = open(AB_ROOT, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0) goto out;
    lock = openat(dir, ".ab-selector.lock", O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB)) goto out;
    fd = openat(dir, "ab-selector.env", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size != 1024 || st.st_uid != geteuid() ||
        read(fd, env, 1024) != 1024) goto out;
    close(fd); fd = -1; env[1024] = 0;
    if (memcmp(env, HEADER, strlen(HEADER)) || memchr(env, 0, 1024)) goto out;
    if (ab_value(env, "ab_schema", schema, sizeof(schema)) || strcmp(schema, "1") ||
        ab_value(env, "ab_active", active, sizeof(active)) || !ab_generation(active) ||
        ab_value(env, "ab_active_revision", active_rev, sizeof(active_rev)) || !ab_revision(active_rev) ||
        ab_value(env, "ab_pending", pending, sizeof(pending)) ||
        ab_value(env, "ab_pending_revision", pending_rev, sizeof(pending_rev)) ||
        ab_value(env, "ab_previous", previous, sizeof(previous)) ||
        ab_value(env, "ab_previous_revision", previous_rev, sizeof(previous_rev))) goto out;
    if ((*previous && (!ab_generation(previous) || !ab_revision(previous_rev) || !strcmp(previous, active))) ||
        (!*previous && *previous_rev)) goto out;
    if (!*pending) { if (!*pending_rev && !AB_CHECKPOINT(dir, 0)) rc = 0; goto out; }
    if (!ab_generation(pending) || !ab_revision(pending_rev) || !strcmp(active, pending)) goto out;
    if (ab_text(AB_CMDLINE, cmdline, sizeof(cmdline))) goto out;
    for (char *p = cmdline; *p; p++) if (*p == ' ' || *p == '\t') *p = '\n';
    if (ab_value(cmdline, "ventuno_generation", selected, sizeof(selected)) || !ab_generation(selected) ||
        ab_value(cmdline, "pv_rev", revision, sizeof(revision)) || !ab_revision(revision)) goto out;
    int promotion = !strcmp(selected, pending) && !strcmp(revision, pending_rev);
    int fallback = !strcmp(selected, active) && !strcmp(revision, active_rev);
    if (!promotion && !fallback) goto out;
    char health[512], ready[8], apps[8], response[32], clock[64];
    if (ab_text(AB_HEALTH, health, sizeof(health)) ||
        ab_value(health, "ready", ready, sizeof(ready)) || strcmp(ready, "1") ||
        ab_value(health, "applications_ready", apps, sizeof(apps)) || strcmp(apps, "1") ||
        ab_value(health, "response_at", response, sizeof(response)) ||
        ab_text(AB_CLOCK, clock, sizeof(clock))) goto out;
    char *end;
    long stamp = strtol(response, &end, 10);
    struct timespec now; clock_gettime(CLOCK_BOOTTIME, &now);
    if (*end || stamp < 0 || stamp > now.tv_sec || now.tv_sec - stamp > 10) goto out;
    long long epoch = strtoll(clock, &end, 10);
    if (epoch < 1735689600 || (*end && strcmp(end, "\n")) || time(NULL) < 1735689600) goto out;
    if (promotion) {
        strcpy(previous, active); strcpy(previous_rev, active_rev);
        strcpy(active, pending); strcpy(active_rev, pending_rev);
    }
    char next[1025];
    int used = snprintf(next, sizeof(next), HEADER
        "ab_schema=1\nab_active=%s\nab_active_revision=%s\nab_pending=\nab_pending_revision=\n"
        "ab_previous=%s\nab_previous_revision=%s\n", active, active_rev, previous, previous_rev);
    if (used < 0 || used >= 1024) goto out;
    /* While pending is present the dispatcher pins the trial/fallback revision.
     * Publish the matching ordinary Pantavisor revision before clearing pending:
     * subsequent boots use grubenv again, including native application rollback.
     * A crash between these writes remains bounded by the pending selector. */
    char revision_env[256];
    snprintf(revision_env, sizeof(revision_env), HEADER "pv_rev=%s\nventuno_attempt=\n", active_rev);
    if (ab_replace(dir, "state/grubenv", revision_env)) goto out;
    if (ab_replace(dir, "ab-selector.env", next)) goto out;
    printf("AB_%s=%s\n", promotion ? "CONFIRMED" : "ROLLBACK_CONFIRMED", active);
    rc = 0;
out:
    if (fd >= 0) close(fd);
    if (lock >= 0) close(lock);
    if (dir >= 0) close(dir);
    return rc;
}

static int ab_fail(void)
{
    if (access(AB_MARKER, F_OK)) return 2;
    int dir = -1, lock = -1, fd = -1, rc = 2;
    char env[1025], cmdline[8192], schema[8], active[96], pending[96], pending_rev[96], selected[96], revision[96];
    dir = open(AB_ROOT, O_RDONLY | O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW);
    if (dir < 0) goto out;
    lock = openat(dir, ".ab-selector.lock", O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (lock < 0 || flock(lock, LOCK_EX | LOCK_NB)) goto out;
    fd = openat(dir, "ab-selector.env", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    struct stat st;
    if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size != 1024 || st.st_uid != geteuid() ||
        read(fd, env, 1024) != 1024) goto out;
    close(fd); fd = -1; env[1024] = 0;
    if (memcmp(env, HEADER, strlen(HEADER)) || memchr(env, 0, 1024) ||
        ab_value(env, "ab_schema", schema, sizeof(schema)) || strcmp(schema, "1") ||
        ab_value(env, "ab_active", active, sizeof(active)) || !ab_generation(active) ||
        ab_value(env, "ab_pending", pending, sizeof(pending)) ||
        ab_value(env, "ab_pending_revision", pending_rev, sizeof(pending_rev))) goto out;
    if ((*pending && (!ab_generation(pending) || !ab_revision(pending_rev) || !strcmp(active, pending))) ||
        (!*pending && *pending_rev)) goto out;
    if (ab_text(AB_CMDLINE, cmdline, sizeof(cmdline))) goto out;
    for (char *p = cmdline; *p; p++) if (*p == ' ' || *p == '\t') *p = '\n';
    if (ab_value(cmdline, "ventuno_generation", selected, sizeof(selected)) ||
        ab_value(cmdline, "pv_rev", revision, sizeof(revision)) || !ab_revision(revision)) goto out;
    if (*pending && !strcmp(selected, pending) && !strcmp(revision, pending_rev)) {
        char budget[256];
        snprintf(budget, sizeof(budget), HEADER "ab_trial_generation=%s\nab_remaining=0\nab_fallbacks=0\n", pending);
        rc = ab_replace(dir, "ab-trial.env", budget);
        if (!rc) printf("AB_TRIAL_REJECTED=%s\n", pending);
    } else if (!strcmp(selected, active)) {
        rc = ab_replace(dir, "ab-control.env", HEADER "ab_recovery=1\n");
        if (!rc) puts("AB_CONFIRMED_GENERATION_UNHEALTHY=1");
    }
out:
    if (fd >= 0) close(fd);
    if (lock >= 0) close(lock);
    if (dir >= 0) close(dir);
    return rc;
}
