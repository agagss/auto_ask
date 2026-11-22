#include <stdio.h>
#include <stdlib.h>
#include "utils.h"

int divide(int a, int b) {
    if (b == 0) {
        fprintf(stderr, "Error: division by zero in utils.c\n");
        abort();
    }

    return a / b;
}