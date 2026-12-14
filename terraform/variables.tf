variable "aws_region" {
  description = "AWS region for the SILEXA EC2 instance"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Name prefix for tagged AWS resources"
  type        = string
  default     = "silexa"
}

variable "instance_type" {
  description = "EC2 instance type (t3.small recommended; use t3.micro with swap for Free Tier)"
  type        = string
  default     = "t3.small"
}

variable "root_volume_size_gb" {
  description = "Root EBS volume size in GB"
  type        = number
  default     = 20
}

variable "swap_size_gb" {
  description = "Swap file size in GB created during cloud-init (0 to disable)"
  type        = number
  default     = 2
}

variable "ssh_cidr_blocks" {
  description = "CIDR blocks allowed to connect over SSH (port 22)"
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "existing_key_name" {
  description = "Name of an existing AWS EC2 key pair (leave empty to create one from public_key)"
  type        = string
  default     = ""
}

variable "public_key" {
  description = "SSH public key content if creating a new AWS key pair"
  type        = string
  default     = ""
}

variable "allocate_elastic_ip" {
  description = "Allocate and associate a static Elastic IP with the EC2 instance"
  type        = bool
  default     = true
}

variable "alert_email" {
  description = "Email address to receive CloudWatch alarm notifications via SNS (optional)"
  type        = string
  default     = ""
}

variable "log_retention_days" {
  description = "CloudWatch log retention in days"
  type        = number
  default     = 30
}
