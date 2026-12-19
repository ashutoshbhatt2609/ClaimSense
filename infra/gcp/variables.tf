variable "project" {
  type        = string
  description = "Google Cloud project ID"
}

variable "domains" {
  type        = list(string)
  description = "Addresses people use. The first is the main one; with TENANCY=multi add one per company"
}

variable "admin_email" {
  type        = string
  description = "The first HR admin"
}

variable "alert_email" {
  type        = string
  description = "Who is told when the service is down"
}

variable "image_tag" {
  type        = string
  default     = ""
  description = "Image tag to run. Leave empty on the first apply, before an image and the secret values exist"
}

variable "primary_region" {
  type    = string
  default = "asia-south1"
}

variable "standby_region" {
  type    = string
  default = "asia-south2"
}

variable "active_region" {
  type        = string
  default     = "asia-south1"
  description = "Where the app runs. Change to the standby region only after promoting the standby database"
}

variable "vertex_location" {
  type    = string
  default = "asia-south1"
}

variable "model_lite" {
  type    = string
  default = "gemini-2.5-flash-lite"
}

variable "model_strong" {
  type    = string
  default = "gemini-2.5-flash"
}

variable "tenancy" {
  type    = string
  default = "single"
}

variable "db_tier" {
  type    = string
  default = "db-custom-2-7680"
}

variable "redis_gb" {
  type    = number
  default = 1
}

variable "max_instances" {
  type    = number
  default = 8
}

variable "extra_env" {
  type        = map(string)
  default     = {}
  description = "Further settings from docs/ENVIRONMENT.md. Not for secrets"
}
