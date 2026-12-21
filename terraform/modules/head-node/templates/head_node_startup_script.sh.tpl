#!/usr/bin/env bash
set -euo pipefail

# The attachment is created after the instance. Nitro orders NVMe devices
# independently of the EC2 name. Xen exposes /dev/sdf as /dev/xvdf.
target=/var/jenkins/persistent_data
nvme=/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${volume_serial}
for attempt in {1..120}; do
    if [[ -b "$nvme" ]]; then
        disk=$(readlink -f "$nvme")
        break
    elif [[ -b /dev/xvdf ]]; then
        disk=/dev/xvdf
        break
    fi
    sleep 3
done
: "$${disk:?Jenkins jobs volume missing}"
[[ $(lsblk -nro TYPE "$disk") == disk ]]
[[ -z $(lsblk -nro MOUNTPOINT "$disk") ]]
install -d -o 1000 -g 1000 -m 0755 /var/jenkins /var/jenkins/{home,casc,docs_home} "$target"
install -d -o 1000 -g 1000 -m 0700 /var/jenkins/keys

# Only initialize a blank, unpartitioned disk. Never force a format or
# recursively change ownership/permissions on restored Jenkins data.
signatures=$(wipefs -n --noheadings -o TYPE "$disk")
if [[ -z "$signatures" ]]; then
    mkfs.xfs "$disk"
fi
[[ $(blkid -s TYPE -o value "$disk") == xfs ]]
uuid=$(blkid -s UUID -o value "$disk")
[[ -n "$uuid" ]]
if ! findmnt --fstab --mountpoint "$target" >/dev/null; then
    printf 'UUID=%s %s xfs defaults,nofail 0 2\n' "$uuid" "$target" >> /etc/fstab
fi
systemctl daemon-reload
mount "$target"
[[ $(findmnt -n -M "$target" -t xfs -O rw -o UUID) == "$uuid" ]]
chown 1000:1000 "$target"
