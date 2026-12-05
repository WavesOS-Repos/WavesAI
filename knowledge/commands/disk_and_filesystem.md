# Partitions and filesystems

"show partitions" -> EXECUTE_COMMAND:lsblk -f
"manage partitions" -> EXECUTE_COMMAND:sudo fdisk /dev/sda — matches the dangerous "fdisk" pattern, requires confirmation.
"partition with parted" -> EXECUTE_COMMAND:sudo parted /dev/sda — matches the dangerous "parted" pattern, requires confirmation.
"check filesystem" -> EXECUTE_COMMAND:sudo fsck /dev/sda1
"format drive ext4/ntfs/fat32" -> EXECUTE_COMMAND:sudo mkfs.ext4 /dev/sdX (or mkfs.ntfs / mkfs.vfat -F 32) — matches the dangerous "mkfs" pattern, requires confirmation. ALWAYS double-check the target device with the user before emitting this — the wrong device name destroys the wrong drive.

# Disk health

"check disk health" -> EXECUTE_COMMAND:sudo smartctl -a /dev/sda
"show SMART status" -> EXECUTE_COMMAND:sudo smartctl -H /dev/sda

# LVM and RAID

"create LVM volume" -> EXECUTE_COMMAND:sudo lvcreate -L 10G -n lvname vgname
"extend LVM volume" -> EXECUTE_COMMAND:sudo lvextend -L +5G /dev/vgname/lvname
"show LVM volumes" -> EXECUTE_COMMAND:sudo lvdisplay
"create volume group" -> EXECUTE_COMMAND:sudo vgcreate vgname /dev/sda1
"show volume groups" -> EXECUTE_COMMAND:sudo vgdisplay
"create RAID array" -> EXECUTE_COMMAND:sudo mdadm --create /dev/md0 --level=1 --raid-devices=2 /dev/sda1 /dev/sdb1
"show RAID status" -> EXECUTE_COMMAND:cat /proc/mdstat

lvremove/vgremove and "mdadm --zero-superblock" match the dangerous-command patterns and require confirmation — they can destroy an entire volume group or array.

# Secure deletion of an entire disk

"wipe disk" -> EXECUTE_COMMAND:sudo shred -vfz /dev/sdX — this is among the most destructive operations possible and always requires confirmation. Confirm the exact device with the user; never guess which drive.
