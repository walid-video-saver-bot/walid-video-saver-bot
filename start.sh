#!/bin/bash
# تشغيل بوتات وليد: الفيديوهات + الوظايف + الترجمة + الاستيكرز في عملية واحدة (الخطة المجانية)
# + تجهيز مساعد يوتيوب (PO-token) لو لسه مش متجهز
set -x

# هوم المستخدم على الاستضافة للقراءة فقط، فبنشتغل من /data (قابل للكتابة)
BASE_DIR=/data
if [ ! -d "$BASE_DIR" ] || [ ! -w "$BASE_DIR" ]; then BASE_DIR="$HOME"; fi

DENO_BIN="$BASE_DIR/bot-bin"
export PATH="$DENO_BIN:$PATH"

if [ ! -x "$DENO_BIN/deno" ]; then
  mkdir -p "$DENO_BIN"
  curl -fsSL -o /tmp/deno.zip "https://github.com/denoland/deno/releases/download/v2.9.8/deno-x86_64-unknown-linux-gnu.zip" \
    && python3 -c "import zipfile;zipfile.ZipFile('/tmp/deno.zip').extractall('$DENO_BIN')" \
    && chmod +x "$DENO_BIN/deno" \
    || echo "WARN: deno setup failed - youtube may stay blocked"
fi

POT_DIR="$BASE_DIR/pot-server"
if [ -f "pot-server/build/generate_once.js" ] && [ ! -f "$POT_DIR/build/generate_once.js" ]; then
  mkdir -p "$POT_DIR"
  cp -r pot-server/* "$POT_DIR"/
fi
if [ -f "$POT_DIR/build/generate_once.js" ] && [ ! -d "$POT_DIR/node_modules" ]; then
  (cd "$POT_DIR" && deno install --allow-scripts=npm:canvas) \
    || echo "WARN: deno install failed - youtube may stay blocked"
fi

exec python main.py
