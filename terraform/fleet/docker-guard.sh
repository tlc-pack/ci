/bin/bash -euo pipefail <<'TVM_FIRST_BOOT' || exit 1
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 022
hook=/usr/local/sbin/tvm-v40-bridge
dir=/etc/systemd/system/docker.service.d
conf=$dir/80-tvm-v40-bridge.conf
property() { systemctl show docker.service --value -p "$1"; }
[[ $EUID == 0 && ! -L $dir ]]
[[ ! -e /home/jenkins/.ssh/authorized_keys && ! -L /home/jenkins/.ssh/authorized_keys ]]
for file in "$hook" "$conf"; do
    [[ ! -e $file && ! -L $file ]]
done
mkdir -p "$dir"
for parent in /usr/local/sbin /etc/systemd/system "$dir"; do
    [[ -d $parent && ! -L $parent && $(stat -c %u "$parent") == 0 ]]
    perms=$(stat -c %a "$parent")
    (( (8#$perms & 0022) == 0 ))
done
systemctl start docker.service
[[ $(property Type) == notify && $(property UnitFileState) == enabled ]]
[[ $(property FragmentPath) == /lib/systemd/system/docker.service ]]
overrides=$(property DropInPaths)
existing=$(property ExecStartPost)
[[ -z $overrides && -z $existing && $(property NeedDaemonReload) == no ]]
unset DOCKER_CONTEXT DOCKER_HOST
local_docker() { docker --host unix:///var/run/docker.sock "$@"; }
running=$(local_docker ps -q)
[[ -z $running && $(local_docker info --format '{{.LiveRestoreEnabled}}') == false ]]
set -C
cat > "$hook" <<'TVM_GUARD'
#!/usr/bin/env bash
# Review copy for the CPU-Small pilot. Default mode only reads the current rules.
# Intended for a root-owned path outside Jenkins on a fresh, idle pilot worker.
set -euo pipefail

case "${1:---check}" in
    --check|--ensure) ;;
    *) echo "Expected --check or --ensure" >&2; exit 2 ;;
esac
(( $# <= 1 )) || exit 2

stop() { echo "STOP: $1" >&2; exit 1; }
first_rule() {
    iptables -w 5 -S "$1" | awk '$1 == "-A" && !found { print; found=1 }'
}

ip link show docker0 >/dev/null || stop "No docker0 bridge"
[[ $(first_rule FORWARD) == "-A FORWARD -j DOCKER-USER" ]] ||
    stop "Review FORWARD ordering"

tag=tvm-v40-imds-test
rule=(-i docker0 -d 169.254.169.254/32 -m comment --comment "$tag" -j REJECT)
if ! iptables -w 5 -C DOCKER-USER "${rule[@]}" 2>/dev/null; then
    [[ ${1:-} == --ensure ]] || stop "Expected rule missing"
    current=$(iptables -w 5 -S DOCKER-USER)
    [[ $current != *"$tag"* ]] || stop "Existing tag has different settings"
    iptables -w 5 -I DOCKER-USER 1 "${rule[@]}"
fi

iptables -w 5 -C DOCKER-USER "${rule[@]}" || stop "Rule verification failed"
rules=$(iptables -w 5 -S DOCKER-USER)
awk -v tag="$tag" '
    $1 == "-A" { n++; if (index($0, tag)) { hits++; pos=n } }
    END { exit !(hits == 1 && pos == 1) }
' <<< "$rules" || stop "Tagged rule must be first and unique"
echo "PASS: docker0 filter present and first"
TVM_GUARD
chmod 755 "$hook"
"$hook" --ensure
printf '[Service]\nExecStartPost=%s --ensure\n' "$hook" > "$conf"
systemctl daemon-reload
[[ $(property DropInPaths) == "$conf" && $(property NeedDaemonReload) == no ]]
[[ $(property ExecStartPost) == *"argv[]=$hook --ensure "* ]]
systemctl is-active --quiet docker.service
"$hook" --check
echo 'PASS: CPU-Small bridge filter installed before Jenkins access'
TVM_FIRST_BOOT
