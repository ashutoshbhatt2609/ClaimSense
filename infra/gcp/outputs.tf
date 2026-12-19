output "load_balancer_ip" {
  description = "Point an A record for every domain at this address"
  value       = google_compute_global_address.app.address
}

output "image" {
  description = "Build and push the production image here (and to the standby region)"
  value       = [for r in local.regions : "${r}-docker.pkg.dev/${var.project}/claimsense/app"]
}
