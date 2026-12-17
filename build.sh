#!/usr/bin/env bash
# Build the NFS Heat DSX plugin and its helper with MinGW-w64 (WinLibs).
set -e
cd "$(dirname "$0")"

find_tool() {
  local name="$1"
  if command -v "$name" >/dev/null 2>&1; then command -v "$name"; return; fi
  find /c/Users/"$USER"/AppData/Local/Microsoft/WinGet/Packages \
       -maxdepth 6 -name "$name" 2>/dev/null | head -1
}

CXX=$(find_tool x86_64-w64-mingw32-g++.exe)
CC=$(find_tool x86_64-w64-mingw32-gcc.exe)
if [ -z "$CXX" ] || [ -z "$CC" ]; then
  echo "MinGW-w64 not found" >&2
  exit 1
fi

mkdir -p build
"$CXX" -O2 -shared -static -o build/NFSHeatDualSenseTriggers.asi main.cpp \
  -Wl,--enable-stdcall-fixup -luser32 -lpsapi
"$CC" -O2 -static -mwindows -o build/NFSHeatDSXHelper.exe dsxhelper.c -lws2_32
echo "built $(pwd)/build/NFSHeatDualSenseTriggers.asi and $(pwd)/build/NFSHeatDSXHelper.exe"
