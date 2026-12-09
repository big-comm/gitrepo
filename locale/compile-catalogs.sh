#!/usr/bin/bash
# Compiles each locale/*.po into usr/share/locale/<language>/LC_MESSAGES/gitrepo.mo
# when that catalog is missing or older than its source.
set -euo pipefail

root=$(cd -- "$(/usr/bin/dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
for catalog in "$root"/locale/*.po; do
	language=${catalog##*/}
	language=${language%.po}
	language=${language//-/_}
	compiled=$root/usr/share/locale/$language/LC_MESSAGES/gitrepo.mo
	[[ $compiled -nt $catalog ]] && continue
	/usr/bin/install -d "${compiled%/*}"
	/usr/bin/msgfmt --check --output-file="$compiled" "$catalog"
done
