#!/bin/sh
# Run inside Certbot. The API and VPN runtime share GID 1000.
set -eu
cd /etc/letsencrypt
case ${1:?Missing certificate domain} in
    .*|*/*) exit 1 ;;
esac
live="live/$1"
archive="archive/$1"

# Older installers made the whole volume world-readable.
for dir in accounts renewal renewal-hooks keys csr; do
    [ ! -d "$dir" ] || chmod 700 "$dir"
done
chmod o-rwx "$archive"/privkey*.pem

chgrp 1000 . live archive "$live" "$archive" "$live/fullchain.pem" "$live/privkey.pem"
chmod 710 . live archive "$live" "$archive"
chmod 640 "$live/fullchain.pem" "$live/privkey.pem"
