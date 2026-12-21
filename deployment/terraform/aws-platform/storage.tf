resource "aws_ecr_repository" "platform" {
  name                 = local.ecr_repository
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false
  tags                 = local.common_tags

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}

resource "aws_s3_bucket" "platform_backups" {
  bucket        = local.backup_bucket_name
  force_destroy = false

  lifecycle {
    prevent_destroy = true
  }

  tags = merge(local.common_tags, { Purpose = "encrypted-platform-control-plane-backups" })
}

resource "aws_s3_bucket_public_access_block" "platform_backups" {
  bucket                  = aws_s3_bucket.platform_backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "platform_backups" {
  bucket = aws_s3_bucket.platform_backups.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "platform_backups" {
  bucket = aws_s3_bucket.platform_backups.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "platform_backups" {
  bucket = aws_s3_bucket.platform_backups.id
  rule {
    id     = "retain-encrypted-control-plane-backups"
    status = "Enabled"
    filter {
      prefix = "control-plane/"
    }
    expiration {
      days = 90
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_policy" "platform_backups_tls" {
  bucket = aws_s3_bucket.platform_backups.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource = [
        aws_s3_bucket.platform_backups.arn,
        "${aws_s3_bucket.platform_backups.arn}/*"
      ]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.platform_backups]
}
