/* Minimal pre-patch Pantavisor unified parser fixture.
 * Copyright (c) 2025 Pantacor Ltd. MIT license, reproduced for patch regression.
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies
 * of the Software, and to permit persons to whom the Software is furnished to
 * do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define IM_APPENGINE 1
#define PV_CGROUP_NAME "pantavisor"
static int pv_config_get_system_init_mode(void) { return 0; }

static char *pv_cgroup_parse_proc_unified(FILE *fd)
{
	char *pvcg, *pname = NULL;
	char buf[128];

	while (fgets(buf, 128, fd)) {
		pvcg = strstr(buf, "/lxc/");
		if (pvcg) {
			pvcg += strlen("/lxc/");
			pvcg[strlen(pvcg) - 1] = '\0';
			pname = strdup(pvcg);
			break;
		}
		size_t len = strlen(buf);

		if (len > 0 && buf[len - 1] == '\n') {
			buf[--len] = '\0';
		}
		if (len >= 3) {
			int i;
			for (i = 0; i < len - 3 && isdigit(buf[i]); i++)
				;
			if (i > 0 && i == len - 3 && strcmp(&buf[i], "::/") == 0) {
				pname = strdup("_pv_");
				break;
			}
			if (i > 0 && pv_config_get_system_init_mode() == IM_APPENGINE &&
			    strcmp(&buf[i], "::/" PV_CGROUP_NAME) == 0) {
				pname = strdup("_pv_");
				break;
			}
		}
	}
	return pname;
}

int main(void) {
    char *name = pv_cgroup_parse_proc_unified(stdin);
    puts(name ? name : "<none>");
    free(name);
    return 0;
}
