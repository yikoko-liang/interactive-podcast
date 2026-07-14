#!/usr/bin/env bash
# 一键提交并推送到远端（main 是保护分支：用 rebase 保持线性历史，避免 force）
# 用法：
#   bash push.sh                 使用默认提交信息（带时间戳）
#   bash push.sh "修复回声过滤"   自定义提交信息
set -e
cd "$(dirname "$0")"

REMOTE_URL="https://github.com/yikoko-liang/interactive-podcast.git"
BRANCH="main"
MSG="${1:-update: $(date '+%Y-%m-%d %H:%M')}"

# ---------- 0. 基本检查 ----------
if [ ! -d .git ]; then
  echo "❌ 当前目录不是 git 仓库，请先 git init 并设置 origin"
  exit 1
fi

if ! git remote get-url origin >/dev/null 2>&1; then
  echo "==> 未设置 origin，自动添加：$REMOTE_URL"
  git remote add origin "$REMOTE_URL"
fi

# ---------- 1. 安全闸门：密钥绝不能上传 ----------
echo "==> 安全检查"
if git ls-files --error-unmatch .env >/dev/null 2>&1; then
  echo "❌ 危险：.env 已被 git 跟踪（含真实密钥）。请先执行："
  echo "     git rm --cached .env"
  echo "   确认 .gitignore 里有 .env 后再重试。"
  exit 1
fi
if [ -f .env ] && ! git check-ignore -q .env; then
  echo "❌ 危险：.env 存在但未被 .gitignore 忽略，中止推送。"
  exit 1
fi
echo "   .env 安全（未跟踪且已忽略）✅"

# ---------- 1.5 推送前自检：语法坏了就别推 ----------
echo "==> 语法自检"
PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python
if ! "$PY" -m py_compile *.py; then
  echo "❌ Python 语法错误，已中止推送"
  exit 1
fi
echo "   Python ✅"
if command -v node >/dev/null 2>&1 && [ -f web/index.html ]; then
  "$PY" - <<'PYEOF'
import re
h = open("web/index.html", encoding="utf-8").read()
m = re.search(r"<script>(.*)</script>", h, re.S)
open("/tmp/_ip_app.js", "w", encoding="utf-8").write(m.group(1) if m else "")
PYEOF
  if ! node --check /tmp/_ip_app.js; then
    echo "❌ 前端 JS 语法错误，已中止推送"
    exit 1
  fi
  echo "   前端 JS ✅"
else
  echo "   （未安装 node，跳过 JS 检查）"
fi

# ---------- 2. 提交 ----------
git add -A
if git diff --cached --quiet; then
  echo "==> 无文件变更，跳过提交"
else
  echo "==> 本次提交的文件："
  git diff --cached --name-status | sed 's/^/     /'
  git commit -q -m "$MSG"
  echo "   已提交：$MSG"
fi

# ---------- 3. 同步远端（rebase，保证快进推送） ----------
echo "==> 拉取并 rebase 远端 $BRANCH"
if ! git pull --rebase origin "$BRANCH"; then
  echo ""
  echo "❌ rebase 出现冲突。请手动解决后继续："
  echo "     解决冲突 -> git add <文件> -> git rebase --continue"
  echo "   放弃本次同步：git rebase --abort"
  exit 1
fi

# ---------- 4. 推送 ----------
echo "==> 推送到 origin/$BRANCH"
git push origin "$BRANCH"

echo ""
echo "✅ 完成。远端提交："
git log --oneline -1
