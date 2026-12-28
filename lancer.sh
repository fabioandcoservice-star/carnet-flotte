#!/bin/bash
# Lance l'application sur cet ordinateur : bash lancer.sh
cd "$(dirname "$0")" || exit 1
deactivate 2>/dev/null
PY=""
for p in python3.13 python3.12 python3.11 python3; do
  if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then PY="$p"; break; fi
done
[ -z "$PY" ] && { echo "Installez Python 3.11 ou plus récent depuis python.org, puis relancez."; exit 1; }
[ -x .venv/bin/python ] || "$PY" -m venv .venv || exit 1
if ! cmp -s requirements.txt .venv/installe.txt; then
  echo "Installation, une minute environ..."
  .venv/bin/python -m pip install -q -r requirements.txt && cp requirements.txt .venv/installe.txt || exit 1
fi
[ -f .cle ] || (umask 077; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > .cle)
export SECRET_KEY="$(cat .cle)" BASE_URL="http://localhost:5050"
echo "Ouvrez http://localhost:5050 dans votre navigateur. Pour arrêter : Ctrl + C."
(sleep 2; command -v open >/dev/null && open http://localhost:5050) &
exec .venv/bin/python -m flask --app app run --port 5050
