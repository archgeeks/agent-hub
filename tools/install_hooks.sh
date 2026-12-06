#!/bin/sh
# 装 git 提交前钩子：每次 git commit 先跑隐私扫描，有命中就不让提交。
cd "$(dirname "$0")/.." || exit 1
cat > .git/hooks/pre-commit <<'H'
#!/bin/sh
exec python3 "$(git rev-parse --show-toplevel)/tools/privacy_scan.py" --staged
H
chmod +x .git/hooks/pre-commit && echo "已装：git commit 前会先跑隐私扫描"
