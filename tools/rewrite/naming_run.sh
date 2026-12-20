#!/usr/bin/env bash
# Runs naming batches (tools/rewrite/naming_batches.py make) through the local OpenCode agent, one batch at a time.
#   tools/rewrite/naming_run.sh A|B|FOLDER FIRST LAST     e.g. naming_run.sh A 1 30   (A = work/naming, B = work/naming_b,
#                                                          or any folder of work/ such as naming_g for the data names)
# Batches that already have an answers file are skipped, so it can be stopped and started again. The agent only sees the
# batch folder; it reads the batch and README and writes answers_NNN.tsv there. Needs MCX_OPENCODE_DIR (config.env).
set -u
cd "$(dirname "$0")/../.."
[ -f config.env ] && { set -a; . ./config.env; set +a; }
: "${MCX_OPENCODE_DIR:?set MCX_OPENCODE_DIR in config.env (see config.example.env)}"
work="${MCX_WORK_DIR:-./work}"
variant=$1 first=$2 last=$3
case $variant in A) folder=naming ;; B) folder=naming_b ;; *) folder=$variant ;; esac
dir=$(cd "$work" && pwd)/$folder
state="$MCX_OPENCODE_DIR/state/$folder"
mkdir -p "$state/share" "$state/state"
for ((n = first; n <= last; n++)); do
    id=$(printf %03d "$n")
    [ -f "$dir/batch_$id.md" ] || break
    [ -f "$dir/answers_$id.tsv" ] && continue
    echo "batch $variant$id"
    PROJECT_DIR="$dir" PROJECT_STATE="$state" timeout 1200 docker compose -f "$MCX_OPENCODE_DIR/docker-compose.yaml" run --rm -T \
        --entrypoint opencode opencode run --title "naming $variant$id" \
        "Read README.md and batch_$id.md in this folder. Then create the file answers_$id.tsv following README.md exactly: one tab-separated line per item you are reasonably sure about. Do not run shell commands. When the file is written, reply with just the number of lines." \
        > "$dir/log_$id.txt" 2>&1 || echo "batch $variant$id failed"
done
