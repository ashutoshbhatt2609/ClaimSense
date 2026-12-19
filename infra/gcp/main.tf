# ClaimSense on Google Cloud in India: Mumbai (asia-south1), with a standby database in Delhi (asia-south2).
#
#   internet -> global load balancer + Cloud Armor -> Cloud Run (active region) -> Cloud SQL, Redis, Cloud Storage
#                                                                              -> Gemini on Vertex AI (Mumbai)
#
# Read README.md in this folder first. `terraform apply` creates paid resources.

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
  # The state file holds the database password. Keep it in a private bucket:
  #   terraform init -backend-config="bucket=<private-bucket>"
  backend "gcs" {
    prefix = "claimsense"
  }
}

provider "google" {
  project = var.project
  region  = var.active_region
}

locals {
  regions  = toset([var.primary_region, var.standby_region])
  failover = var.active_region != var.primary_region
  db_host  = local.failover ? google_sql_database_instance.standby.private_ip_address : google_sql_database_instance.main.private_ip_address
  # Values you add yourself with `gcloud secrets versions add`; Terraform only creates the empty secrets.
  your_secrets = toset(["DATA_ENCRYPTION_KEY", "AUDIT_SIGNING_KEY", "METRICS_TOKEN", "ADMIN_PASSWORD"])
}

resource "google_project_service" "apis" {
  for_each = toset(["run", "sqladmin", "redis", "secretmanager", "aiplatform", "artifactregistry", "compute",
  "servicenetworking", "monitoring"])
  service            = "${each.key}.googleapis.com"
  disable_on_destroy = false
}

# ------------------------------------------------------------------ private network
resource "google_compute_network" "main" {
  name                    = "claimsense"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}

resource "google_compute_subnetwork" "run" {
  for_each                 = local.regions
  name                     = "claimsense-${each.key}"
  region                   = each.key
  network                  = google_compute_network.main.id
  ip_cidr_range            = each.key == var.primary_region ? "10.10.0.0/22" : "10.20.0.0/22"
  private_ip_google_access = true
}

resource "google_compute_global_address" "services" {
  name          = "claimsense-services"
  purpose       = "VPC_PEERING"
  address_type  = "INTERNAL"
  prefix_length = 16
  network       = google_compute_network.main.id
  depends_on    = [google_compute_subnetwork.run] # so the range does not overlap them
}

resource "google_service_networking_connection" "services" {
  network                 = google_compute_network.main.id
  service                 = "servicenetworking.googleapis.com"
  reserved_peering_ranges = [google_compute_global_address.services.name]
}

# ------------------------------------------------------------------ database: two zones in Mumbai + a copy in Delhi
resource "random_password" "db" {
  length  = 40
  special = false
}

resource "google_sql_database_instance" "main" {
  name                = "claimsense-main"
  database_version    = "POSTGRES_16"
  region              = var.primary_region
  deletion_protection = true
  depends_on          = [google_service_networking_connection.services]

  settings {
    tier              = var.db_tier
    edition           = "ENTERPRISE"
    availability_type = "REGIONAL" # automatic failover between two zones
    disk_autoresize   = true

    backup_configuration {
      enabled                        = true
      location                       = var.standby_region # backups survive the loss of Mumbai
      start_time                     = "20:30"            # 02:00 IST
      point_in_time_recovery_enabled = true
      transaction_log_retention_days = 7
      backup_retention_settings {
        retained_backups = 30
      }
    }
    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }
    insights_config {
      query_insights_enabled = true
    }
  }
}

resource "google_sql_database_instance" "standby" {
  name                 = "claimsense-standby"
  database_version     = "POSTGRES_16"
  region               = var.standby_region
  master_instance_name = local.failover ? null : google_sql_database_instance.main.name
  instance_type        = local.failover ? "CLOUD_SQL_INSTANCE" : "READ_REPLICA_INSTANCE" # promoted during a failover
  deletion_protection  = true

  settings {
    tier            = var.db_tier
    edition         = "ENTERPRISE"
    disk_autoresize = true
    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
    }
  }
}

resource "google_sql_database" "app" {
  name     = "claimsense"
  instance = google_sql_database_instance.main.name
}

resource "google_sql_user" "app" {
  name     = "claimsense"
  instance = google_sql_database_instance.main.name
  password = random_password.db.result
}

# ------------------------------------------------------------------ cache, files, secrets
resource "google_redis_instance" "cache" {
  name               = "claimsense-${var.active_region}"
  region             = var.active_region
  tier               = "STANDARD_HA"
  memory_size_gb     = var.redis_gb
  redis_version      = "REDIS_7_2"
  authorized_network = google_compute_network.main.id
  connect_mode       = "PRIVATE_SERVICE_ACCESS"
  redis_configs      = { maxmemory-policy = "allkeys-lru" }
  depends_on         = [google_service_networking_connection.services]
  lifecycle {
    create_before_destroy = true # in a failover the old region may not answer, so do not wait for it
  }
}

resource "google_storage_bucket" "files" {
  name                        = "${var.project}-claimsense-files"
  location                    = "IN" # both copies stay in India
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  custom_placement_config {
    data_locations = [upper(var.primary_region), upper(var.standby_region)]
  }
  versioning {
    enabled = true
  }
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      days_since_noncurrent_time = 30
    }
  }
}

resource "google_secret_manager_secret" "yours" {
  for_each  = local.your_secrets
  secret_id = "claimsense-${each.key}"
  replication {
    user_managed {
      dynamic "replicas" {
        for_each = local.regions
        content {
          location = replicas.value
        }
      }
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret" "database_url" {
  secret_id = "claimsense-DATABASE_URL"
  replication {
    user_managed {
      dynamic "replicas" {
        for_each = local.regions
        content {
          location = replicas.value
        }
      }
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "database_url" {
  secret      = google_secret_manager_secret.database_url.id
  secret_data = "postgresql://claimsense:${random_password.db.result}@${local.db_host}:5432/claimsense?sslmode=require"
}

resource "google_secret_manager_secret" "replica_url" {
  secret_id = "claimsense-DATABASE_REPLICA_URL"
  replication {
    user_managed {
      dynamic "replicas" {
        for_each = local.regions
        content {
          location = replicas.value
        }
      }
    }
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "replica_url" {
  secret      = google_secret_manager_secret.replica_url.id
  secret_data = "postgresql://claimsense:${random_password.db.result}@${google_sql_database_instance.standby.private_ip_address}:5432/claimsense?sslmode=require"
}

# ------------------------------------------------------------------ the app's identity: only what it needs
resource "google_service_account" "app" {
  account_id   = "claimsense-app"
  display_name = "ClaimSense application"
}

resource "google_project_iam_member" "vertex" {
  project = var.project
  role    = "roles/aiplatform.user"
  member  = google_service_account.app.member
}

resource "google_storage_bucket_iam_member" "files" {
  bucket = google_storage_bucket.files.name
  role   = "roles/storage.objectAdmin"
  member = google_service_account.app.member
}

resource "google_secret_manager_secret_iam_member" "read" {
  for_each = merge({ for k, s in google_secret_manager_secret.yours : k => s.id }, {
    DATABASE_URL         = google_secret_manager_secret.database_url.id
    DATABASE_REPLICA_URL = google_secret_manager_secret.replica_url.id
  })
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.app.member
}

resource "google_artifact_registry_repository" "images" {
  for_each      = local.regions # push every release to both, so a failover never waits for an image
  location      = each.key
  repository_id = "claimsense"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# ------------------------------------------------------------------ the app
resource "google_cloud_run_v2_service" "app" {
  count               = var.image_tag == "" ? 0 : 1 # first apply: no image yet
  name                = "claimsense"
  location            = var.active_region
  ingress             = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"
  deletion_protection = false

  template {
    service_account                  = google_service_account.app.email
    timeout                          = "120s"
    max_instance_request_concurrency = 80
    scaling {
      min_instance_count = 2
      max_instance_count = var.max_instances
    }
    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = google_compute_network.main.id
        subnetwork = google_compute_subnetwork.run[var.active_region].id
      }
    }
    containers {
      image = "${var.active_region}-docker.pkg.dev/${var.project}/claimsense/app:${var.image_tag}"
      ports {
        container_port = 8000
      }
      resources {
        limits            = { cpu = "2", memory = "4Gi" }
        cpu_idle          = false # background jobs and cache warming run between requests
        startup_cpu_boost = true
      }
      startup_probe {
        http_get {
          path = "/ready"
        }
        initial_delay_seconds = 10
        period_seconds        = 5
        failure_threshold     = 48
      }
      liveness_probe {
        http_get {
          path = "/health"
        }
        period_seconds = 30
      }

      dynamic "env" {
        for_each = merge({
          APP_ENV             = "production"
          COOKIE_SECURE       = "1"
          FORWARDED_ALLOW_IPS = "*" # only the load balancer can reach the service
          PUBLIC_URL          = "https://${var.domains[0]}"
          ADMIN_EMAIL         = var.admin_email
          TENANCY             = var.tenancy
          WEB_CONCURRENCY     = "2"
          DB_POOL_SIZE        = "5" # x 2 workers x instances; keep the total under the database's limit
          DB_MAX_OVERFLOW     = "5"
          CACHE_BACKEND       = "redis"
          REDIS_URL           = "redis://${google_redis_instance.cache.host}:${google_redis_instance.cache.port}/0"
          FILE_STORAGE        = "gcs"
          STORAGE_BUCKET      = google_storage_bucket.files.name
          ANALYTICS_EXPORT    = "1"
          LLM_PROVIDER        = "vertex"
          VERTEX_PROJECT      = var.project
          VERTEX_LOCATION     = var.vertex_location
          MODEL_LITE          = var.model_lite
          MODEL_STRONG        = var.model_strong
          EMBEDDER            = "bge"
          RERANKER            = "cross"
          SEED_SAMPLE_POLICIES = "0" # HR uploads the real policies
        }, var.extra_env)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = setunion(local.your_secrets, ["DATABASE_URL"], local.failover ? [] : ["DATABASE_REPLICA_URL"])
        content {
          name = env.value
          value_source {
            secret_key_ref {
              secret  = "claimsense-${env.value}"
              version = "latest"
            }
          }
        }
      }
    }
  }
  depends_on = [google_secret_manager_secret_iam_member.read, google_secret_manager_secret_version.database_url,
  google_secret_manager_secret_version.replica_url]
  lifecycle {
    create_before_destroy = true
  }
}

# The app has its own sign-in; the load balancer is the only network path to it.
resource "google_cloud_run_v2_service_iam_member" "public" {
  count    = length(google_cloud_run_v2_service.app)
  name     = google_cloud_run_v2_service.app[0].name
  location = var.active_region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ------------------------------------------------------------------ HTTPS entry point
resource "google_compute_region_network_endpoint_group" "app" {
  name                  = "claimsense-${var.active_region}"
  region                = var.active_region
  network_endpoint_type = "SERVERLESS"
  cloud_run {
    service = "claimsense"
  }
  lifecycle {
    create_before_destroy = true # a failover swaps it under the running load balancer
  }
}

resource "google_compute_security_policy" "edge" {
  name = "claimsense"
  rule {
    action   = "throttle"
    priority = 1000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    rate_limit_options {
      conform_action = "allow"
      exceed_action  = "deny(429)"
      enforce_on_key = "IP"
      rate_limit_threshold {
        count        = 3000 # per address per minute: a whole office can share one address
        interval_sec = 60
      }
    }
  }
  rule {
    action   = "allow"
    priority = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }
}

resource "google_compute_backend_service" "app" {
  name                  = "claimsense"
  load_balancing_scheme = "EXTERNAL_MANAGED"
  security_policy       = google_compute_security_policy.edge.id
  backend {
    group = google_compute_region_network_endpoint_group.app.id
  }
}

resource "google_compute_url_map" "https" {
  name            = "claimsense"
  default_service = google_compute_backend_service.app.id
}

resource "google_compute_managed_ssl_certificate" "app" {
  name = "claimsense-${substr(md5(join(",", var.domains)), 0, 8)}"
  managed {
    domains = var.domains
  }
  lifecycle {
    create_before_destroy = true
  }
}

resource "google_compute_ssl_policy" "modern" {
  name            = "claimsense"
  profile         = "MODERN"
  min_tls_version = "TLS_1_2"
}

resource "google_compute_target_https_proxy" "app" {
  name             = "claimsense"
  url_map          = google_compute_url_map.https.id
  ssl_certificates = [google_compute_managed_ssl_certificate.app.id]
  ssl_policy       = google_compute_ssl_policy.modern.id
}

resource "google_compute_global_address" "app" {
  name = "claimsense"
}

resource "google_compute_global_forwarding_rule" "https" {
  name                  = "claimsense-https"
  ip_address            = google_compute_global_address.app.id
  port_range            = "443"
  target                = google_compute_target_https_proxy.app.id
  load_balancing_scheme = "EXTERNAL_MANAGED"
}

# ------------------------------------------------------------------ tell someone when it is down
resource "google_monitoring_notification_channel" "email" {
  display_name = "ClaimSense on call"
  type         = "email"
  labels       = { email_address = var.alert_email }
}

resource "google_monitoring_uptime_check_config" "ready" {
  display_name = "ClaimSense /ready"
  period       = "60s"
  timeout      = "10s"
  http_check {
    path         = "/ready"
    port         = 443
    use_ssl      = true
    validate_ssl = true
  }
  monitored_resource {
    type   = "uptime_url"
    labels = { project_id = var.project, host = var.domains[0] }
  }
}

resource "google_monitoring_alert_policy" "down" {
  display_name          = "ClaimSense is down"
  combiner              = "OR"
  notification_channels = [google_monitoring_notification_channel.email.id]
  conditions {
    display_name = "/ready fails from several places"
    condition_threshold {
      filter          = "resource.type = \"uptime_url\" AND metric.type = \"monitoring.googleapis.com/uptime_check/check_passed\" AND metric.labels.check_id = \"${google_monitoring_uptime_check_config.ready.uptime_check_id}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "120s"
      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.host"]
      }
    }
  }
}
