#!/bin/sh
set -eu

exec taskiq scheduler worker.scheduler:scheduler --skip-first-run --update-interval 1
