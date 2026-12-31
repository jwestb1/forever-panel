FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    systemd systemd-sysv dbus polkitd sudo python3 mysql-server git procps iproute2 curl ca-certificates bsdutils bsdextrautils >/dev/null
RUN systemctl mask systemd-udevd.service systemd-resolved.service getty.target console-getty.service systemd-logind.service || true
COPY tests/container/setup.sh tests/container/fakeserver.py /test/
RUN bash /test/setup.sh
STOPSIGNAL SIGRTMIN+3
CMD ["/bin/bash", "-c", "mount -o remount,rw /sys/fs/cgroup; exec /sbin/init"]
