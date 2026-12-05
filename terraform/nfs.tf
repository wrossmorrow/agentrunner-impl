# Lightweight internal NFSv4 server for RWX AgenticRunnerBuildCache PVCs.
# Avoids GCP Filestore's 1 TiB (~$200/mo) minimum while remaining VPC-private
# and compatible with GKE Autopilot (which blocks hostPath and privileged NFS pods).

resource "google_compute_address" "build_cache_nfs" {
  name         = "${var.cluster_name}-build-cache-nfs"
  region       = var.region
  address_type = "INTERNAL"
  subnetwork   = google_compute_subnetwork.gke.id

  depends_on = [google_project_service.apis]
}

resource "google_compute_disk" "build_cache_nfs" {
  name = "${var.cluster_name}-build-cache-nfs-data"
  type = "pd-balanced"
  zone = "${var.region}-a"
  size = var.build_cache_disk_gb

  depends_on = [google_project_service.apis]
}

resource "google_compute_firewall" "build_cache_nfs" {
  name    = "${var.cluster_name}-allow-build-cache-nfs"
  network = google_compute_network.vpc.name

  allow {
    protocol = "tcp"
    ports    = ["2049"]
  }

  source_ranges = [
    var.subnet_cidr,
    var.pods_cidr,
  ]
  target_tags = ["build-cache-nfs"]
}

resource "google_compute_instance" "build_cache_nfs" {
  name         = "${var.cluster_name}-build-cache-nfs"
  machine_type = var.build_cache_machine_type
  zone         = "${var.region}-a"
  tags         = ["build-cache-nfs"]

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      size  = 10
      type  = "pd-standard"
    }
  }

  attached_disk {
    source      = google_compute_disk.build_cache_nfs.id
    device_name = "build-cache"
  }

  network_interface {
    subnetwork = google_compute_subnetwork.gke.id
    network_ip = google_compute_address.build_cache_nfs.address
  }

  metadata = {
    enable-oslogin = "TRUE"
  }

  metadata_startup_script = <<-EOF
    #!/usr/bin/env bash
    set -euo pipefail

    DEV="/dev/disk/by-id/google-build-cache"
    MNT="/srv/nfs/cache"

    if ! blkid "$DEV" >/dev/null 2>&1; then
      mkfs.ext4 -m 0 -E lazy_itable_init=0,lazy_journal_init=0,discard "$DEV"
    fi

    mkdir -p "$MNT"
    if ! grep -qs "$MNT" /etc/fstab; then
      UUID="$(blkid -s UUID -o value "$DEV")"
      echo "UUID=$UUID $MNT ext4 discard,defaults,nofail 0 2" >> /etc/fstab
    fi
    mountpoint -q "$MNT" || mount "$MNT"

    mkdir -p "$MNT/go" "$MNT/rust" "$MNT/java"
    chmod 0777 "$MNT" "$MNT/go" "$MNT/rust" "$MNT/java"

    if ! dpkg -s nfs-kernel-server >/dev/null 2>&1; then
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y -qq nfs-kernel-server
    fi

    cat >/etc/exports <<EXPORTS
    $MNT ${var.subnet_cidr}(rw,async,no_subtree_check,no_root_squash) ${var.pods_cidr}(rw,async,no_subtree_check,no_root_squash)
    EXPORTS

    exportfs -ra
    systemctl enable --now nfs-kernel-server
    systemctl restart nfs-kernel-server
  EOF

  service_account {
    email  = google_service_account.gke_nodes.email
    scopes = ["https://www.googleapis.com/auth/logging.write"]
  }

  depends_on = [
    google_compute_router_nat.nat,
    google_compute_firewall.build_cache_nfs,
  ]
}
