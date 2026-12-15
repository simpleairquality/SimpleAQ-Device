ARG BASE_IMAGE=debian:bookworm
FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND noninteractive

RUN apt-get -y update && \
    apt-get -y install --no-install-recommends \
        git vim parted \
        quilt coreutils qemu-user-static debootstrap zerofree zip dosfstools \
        libarchive-tools libcap2-bin rsync grep udev xz-utils curl xxd file kmod bc \
        binfmt-support ca-certificates fdisk gpg pigz arch-test \
        qemu-utils kpartx\
    && rm -rf /var/lib/apt/lists/*

COPY . /pi-gen/
COPY ./SimpleAQ-Device/ /simpleaq/
# The tests run in CI (.github/workflows/tests.yml), not on devices.
RUN rm -rf /simpleaq/tests /simpleaq/test_*.py /simpleaq/test_*.json /simpleaq/conftest.py

VOLUME [ "/pi-gen/work", "/pi-gen/deploy"]
