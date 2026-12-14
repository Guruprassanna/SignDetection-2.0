data "aws_vpc" "default" {
  default = true
}

data "aws_ami" "ubuntu_24_04" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

resource "aws_key_pair" "silexa" {
  count      = var.existing_key_name == "" && var.public_key != "" ? 1 : 0
  key_name   = "${var.project_name}-deploy-key"
  public_key = var.public_key
}

resource "aws_security_group" "silexa" {
  name        = "${var.project_name}-sg"
  description = "Allow SSH, HTTP, and HTTPS for SILEXA"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "SSH access"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = var.ssh_cidr_blocks
  }

  ingress {
    description = "HTTP (Nginx and Let's Encrypt ACME)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTPS (Nginx SSL)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Allow all outbound traffic"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name    = "${var.project_name}-sg"
    Project = var.project_name
  }
}

locals {
  effective_key_name = (
    var.existing_key_name != ""
    ? var.existing_key_name
    : (length(aws_key_pair.silexa) > 0 ? aws_key_pair.silexa[0].key_name : null)
  )
}

resource "aws_instance" "silexa" {
  ami                         = data.aws_ami.ubuntu_24_04.id
  instance_type               = var.instance_type
  key_name                    = local.effective_key_name
  iam_instance_profile        = aws_iam_instance_profile.ec2_cloudwatch.name
  vpc_security_group_ids      = [aws_security_group.silexa.id]
  associate_public_ip_address = true

  root_block_device {
    volume_size = var.root_volume_size_gb
    volume_type = "gp3"
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    swap_size_gb = var.swap_size_gb
    project_name = var.project_name
  })

  tags = {
    Name    = "${var.project_name}-server"
    Project = var.project_name
  }
}

resource "aws_eip" "silexa" {
  count  = var.allocate_elastic_ip ? 1 : 0
  domain = "vpc"

  tags = {
    Name    = "${var.project_name}-eip"
    Project = var.project_name
  }
}

resource "aws_eip_association" "silexa" {
  count         = var.allocate_elastic_ip ? 1 : 0
  instance_id   = aws_instance.silexa.id
  allocation_id = aws_eip.silexa[0].id
}
