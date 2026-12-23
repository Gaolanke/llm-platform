#!/bin/sh
# 几组测试互不影响，同时跑。
cd "$(dirname "$0")" || exit 1
out=$(mktemp -d); code=0
set -- test_units test_real_mode test_flow.Flow test_flow.Trouble test_flow.Recover
for t in "$@"; do (python3 -B -W ignore -m unittest "$t" >"$out/$t" 2>&1; echo $? >"$out/$t.code") & done
wait
for t in "$@"; do
  if [ "$(cat "$out/$t.code")" = 0 ]; then echo "通过  $t（$(grep -o 'Ran .*' "$out/$t")）"; else echo "失败  $t"; tail -n 40 "$out/$t"; code=1; fi
done
rm -r "$out"; exit $code
