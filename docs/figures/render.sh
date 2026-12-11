#!/usr/bin/env bash
# Rebuild the documentation diagrams. A figure with a generator (src/<name>.py) is rewritten first;
# architecture.svg is hand-written. Headless Chrome exports each <name>.svg to <name>.png at 2x, and
# Pillow quantizes it so every PNG stays under the 500 KB pre-commit limit.
#
#   docs/figures/render.sh            # every figure
#   docs/figures/render.sh storage    # one figure
set -euo pipefail
cd "$(dirname "$0")"
CHROME=${CHROME:-"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}
[ -x "$CHROME" ] || CHROME=$(command -v google-chrome || command -v chromium)
for svg in ${1:-*}.svg; do
    name=${svg%.svg}
    [ -f "src/$name.py" ] && python3 "src/$name.py" "$svg"
    w=$(sed -n 's/.*<svg[^>]* width="\([0-9]*\)".*/\1/p' "$svg" | head -1)
    h=$(sed -n 's/.*<svg[^>]* height="\([0-9]*\)".*/\1/p' "$svg" | head -1)
    "$CHROME" --headless --disable-gpu --hide-scrollbars --force-device-scale-factor=2 \
        --window-size="$w,$h" --screenshot="$PWD/$name.png" "file://$PWD/$svg" >/dev/null 2>&1
    python3 -c "from PIL import Image; Image.open('$name.png').convert('RGB').quantize(256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save('$name.png', optimize=True)"
    echo "$name.png $(( $(wc -c < "$name.png") / 1024 )) KB"
done
