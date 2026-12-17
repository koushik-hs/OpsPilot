#!/bin/sh
set -eu

config=/etc/nginx/runtime/nginx.conf
initialized=/tmp/nginx-config-initialized
if [ ! -e "$initialized" ]; then
    # Seed only on this container's first start. A restart must use the runtime file.
    if [ ! -e "$config" ] && [ ! -L "$config" ]; then
        cp -n /etc/nginx/nginx.good.conf "$config"
    fi
    touch "$initialized"
fi

# Nginx writes access logs as JSON. Preserve the native error message in JSON too.
errors=/tmp/nginx-errors
rm -f "$errors"
mkfifo "$errors"
awk '
    function escape(value,    result, i, byte) {
        for (i = 1; i <= length(value); i++) {
            byte = substr(value, i, 1)
            if (byte == "\\" || byte == "\"") result = result "\\" byte
            else if (byte == "\t") result = result "\\t"
            else if (byte == "\r") result = result "\\r"
            else if (byte ~ /[[:cntrl:]]/) result = result "?"
            else result = result byte
        }
        return result
    }
    {
        level = "ERROR"
        if (match($0, /\[[a-z]+\]/)) {
            level = toupper(substr($0, RSTART + 1, RLENGTH - 2))
            if (level == "WARN") level = "WARNING"
        }
        timestamp = strftime("%Y-%m-%dT%H:%M:%SZ", systime())
        printf "{\"timestamp\":\"%s\",\"service\":\"nginx\",\"level\":\"%s\",\"message\":\"%s\"}\n", timestamp, level, escape($0)
        fflush()
    }
' < "$errors" >&2 &

exec nginx -e stderr -c "$config" -g 'daemon off;' 2> "$errors"
