output "instance_id" {
  description = "EC2 instance ID"
  value       = aws_instance.silexa.id
}

output "public_ip" {
  description = "Public IPv4 address (Elastic IP if enabled)"
  value       = var.allocate_elastic_ip ? aws_eip.silexa[0].public_ip : aws_instance.silexa.public_ip
}

output "security_group_id" {
  description = "Security group ID attached to the EC2 instance"
  value       = aws_security_group.silexa.id
}

output "ssh_command" {
  description = "SSH command to connect to the instance"
  value       = "ssh -i <path-to-key.pem> ubuntu@${var.allocate_elastic_ip ? aws_eip.silexa[0].public_ip : aws_instance.silexa.public_ip}"
}
