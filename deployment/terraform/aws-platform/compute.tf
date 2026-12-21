data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"]

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-noble-24.04-amd64-server-*"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

resource "aws_instance" "platform" {
  ami                         = data.aws_ami.ubuntu.id
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.platform.id
  vpc_security_group_ids      = [aws_security_group.platform.id]
  iam_instance_profile        = aws_iam_instance_profile.host.name
  key_name                    = var.ssh_key_name
  associate_public_ip_address = true
  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    aws_region                = var.aws_region
    volume_id                 = aws_ebs_volume.platform_data.id
    storage_helper_base64     = base64encode(file("${path.module}/../../scripts/helpers/configure_docker_storage.py"))
    data_volume_script_base64 = base64encode(file("${path.module}/../../scripts/initialize-data-volume.sh"))
  })

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    encrypted   = true
    volume_type = "gp3"
    volume_size = var.host_disk_gib
  }

  tags = merge(local.common_tags, { Name = "${var.name_prefix}-host" })
}

resource "aws_ebs_volume" "platform_data" {
  availability_zone = aws_subnet.platform.availability_zone
  size              = var.docker_data_disk_gib
  type              = "gp3"
  encrypted         = true
  final_snapshot    = true
  tags = merge(local.common_tags, {
    Name    = "${var.name_prefix}-docker-data"
    Purpose = "devops-hub-docker-data"
  })

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_volume_attachment" "platform_data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.platform_data.id
  instance_id = aws_instance.platform.id
}
