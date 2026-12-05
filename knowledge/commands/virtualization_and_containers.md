# Docker

"list docker containers" -> EXECUTE_COMMAND:docker ps -a
"run a docker container" -> EXECUTE_COMMAND:docker run -d --name <container> <image>
"stop/remove a docker container" -> EXECUTE_COMMAND:docker stop <container> (or docker rm <container>)
"list docker images" -> EXECUTE_COMMAND:docker images
"pull a docker image" -> EXECUTE_COMMAND:docker pull <image>:<tag>
"build a docker image" -> EXECUTE_COMMAND:docker build -t <name>:<tag> .
"docker logs" -> EXECUTE_COMMAND:docker logs <container>

# Podman

"list podman containers" -> EXECUTE_COMMAND:podman ps -a
"run a podman container" -> EXECUTE_COMMAND:podman run -d --name <container> <image>

# Chroot and VMs

"create a chroot" -> EXECUTE_COMMAND:sudo chroot /path/to/root /bin/bash
"start a qemu VM" -> EXECUTE_COMMAND:qemu-system-x86_64 -hda disk.img -m 2048
"list VMs" -> EXECUTE_COMMAND:virsh list --all
"start a VM" -> EXECUTE_COMMAND:virsh start <vmname>
