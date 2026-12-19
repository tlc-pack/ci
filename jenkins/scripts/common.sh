#!/bin/bash
# shellcheck disable=SC2129

echo "ENVIRONMENT=prod" >> "$GITHUB_ENV"
echo "STATE_PATH=tvm-ci-prod" >> "$GITHUB_ENV"
echo "OAUTH_CLIENT_ID=${OAUTH_CLIENT_ID_PROD}" >> "$GITHUB_ENV"
echo "OAUTH_CLIENT_SECRET=${OAUTH_CLIENT_SECRET_PROD}" >> "$GITHUB_ENV"

echo 'JENKINS_PRIV_KEY<<EOF' >> "$GITHUB_ENV"
echo "$JENKINS_PRIV_KEY_PROD" >> "$GITHUB_ENV"
echo 'EOF' >> "$GITHUB_ENV"
export JENKINS_PRIV_KEY="$JENKINS_PRIV_KEY_PROD"

# The existing Jenkins secret may contain literal newline escapes. Only
# normalize the input used to derive the agent public key.
public_key=$(ssh-keygen -y -P '' -f <(
  printf '%s\n' "$JENKINS_PRIV_KEY" | sed 's/\\r//g;s/\\n/\n/g;s/\r//g'
)) || exit 1
printf 'JENKINS_PUB_KEY=%s\n' "$public_key" >> "$GITHUB_ENV"
