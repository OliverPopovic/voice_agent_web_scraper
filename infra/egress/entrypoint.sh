#!/bin/sh
# Renders the Smokescreen config + hostname ACL from environment variables, then starts it.
#
#   CRAWL_ALLOWED_HOSTS               approved crawl hostnames (comma-separated, exact)
#   CRAWL_SUBRESOURCE_ALLOWED_HOSTS   extra hosts the browser may load assets from
#   EGRESS_EXTRA_ALLOWED_DOMAINS      test/demo overlay only (fixture hostnames)
#   EGRESS_ALLOW_ADDRESSES            test/demo overlay only: exact IP:PORT exceptions
#
# The base compose file sets neither EGRESS_* variable, so normal mode has no
# private-address exception at all.
set -eu

CONFIG_DIR=/etc/smokescreen
ACL_FILE="$CONFIG_DIR/acl.yaml"
CONFIG_FILE="$CONFIG_DIR/config.yaml"

emit_list() {
  # $1 = comma-separated values; prints YAML list items with the given indent ($2)
  echo "$1" | tr ',' '\n' | while IFS= read -r item; do
    item=$(echo "$item" | tr -d ' ' | tr 'A-Z' 'a-z')
    [ -n "$item" ] && printf '%s- "%s"\n' "$2" "$item"
  done
  return 0
}

ALLOWED="${CRAWL_ALLOWED_HOSTS:-},${CRAWL_SUBRESOURCE_ALLOWED_HOSTS:-},${EGRESS_EXTRA_ALLOWED_DOMAINS:-},api.openai.com"

# CRAWL_ALLOW_ANY_PUBLIC_HOST=true switches the hostname ACL to "open". The IP rules below are
# independent of the ACL: private, loopback, link-local, CGNAT and metadata addresses stay denied.
ACTION=enforce
case "${CRAWL_ALLOW_ANY_PUBLIC_HOST:-false}" in
  true|TRUE|True|1|yes) ACTION=open ;;
esac

{
  echo "---"
  echo "version: v1"
  echo "services: []"
  echo "default:"
  echo "  project: crawler"
  echo "  action: $ACTION"
  echo "  allowed_domains:"
  emit_list "$ALLOWED" "    "
} > "$ACL_FILE"

{
  echo "---"
  echo "port: 4750"
  echo "acl_file: $ACL_FILE"
  echo "allow_missing_role: true"
  echo "connect_timeout: 10s"
  echo "max_concurrent_connect_tunnels: 32"
  if [ -n "${EGRESS_ALLOW_ADDRESSES:-}" ]; then
    echo "allow_addresses:"
    emit_list "$EGRESS_ALLOW_ADDRESSES" "  "
  fi
} > "$CONFIG_FILE"

echo "egress: hostname policy: $ACTION; listed domains:" $(grep -c '^    - ' "$ACL_FILE") "; address exceptions: ${EGRESS_ALLOW_ADDRESSES:-none}"
exec /usr/local/bin/smokescreen --config-file "$CONFIG_FILE"
