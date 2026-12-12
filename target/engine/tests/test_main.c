/*
 * test_main.c - runs every libtrace-engine test suite. Exit 0 iff all checks pass.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "test_util.h"

int main(void)
{
    printf("parse\n");
    suite_parse();
    printf("checker\n");
    suite_checker();
    printf("stub\n");
    suite_stub();
    printf("json\n");
    suite_json();
    printf("%d checks, %d failures, %s\n", t_checks, t_failures, t_failures ? "FAIL" : "PASS");
    return t_failures ? 1 : 0;
}
