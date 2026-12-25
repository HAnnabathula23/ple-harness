#!/bin/bash
# The self-test's own grader. It grades as an unprivileged user, as some of the
# kit's graders do (eval/README.md), so a grading file that such a user cannot
# read fails here, in minutes, and not after hours of model time.
score=$(su -s /bin/bash nobody -c 'python3 /tests/check.py') || score=0
echo "score: ${score:-0}"
echo "${score:-0}" > /logs/verifier/reward.txt
