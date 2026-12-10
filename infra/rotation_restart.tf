# The UI reads DB_PASSWORD only at task start (ECS secret injection). When the RDS-managed
# secret rotates, force a new deployment of the same task definition so tasks pick up the
# new password. Uses EventBridge -> SSM Automation (no Lambda code to maintain).

data "aws_caller_identity" "current" {}

data "aws_secretsmanager_secret" "frontend_rds_master" {
  count = var.enable_frontend_rds ? 1 : 0
  arn   = aws_db_instance.frontend[0].master_user_secret[0].secret_arn
}

resource "aws_ssm_document" "ui_restart" {
  count           = var.enable_frontend_rds ? 1 : 0
  name            = "ne-triage-poc-ui-restart"
  document_type   = "Automation"
  document_format = "YAML"

  content = yamlencode({
    schemaVersion = "0.3"
    description   = "Force a new deployment of the NE Triage UI service (same task definition) after DB secret rotation."
    assumeRole    = "{{ AutomationAssumeRole }}"
    parameters = {
      AutomationAssumeRole = { type = "String" }
    }
    mainSteps = [{
      name   = "ForceNewDeployment"
      action = "aws:executeAwsApi"
      inputs = {
        Service            = "ecs"
        Api                = "UpdateService"
        cluster            = aws_ecs_cluster.poc.name
        service            = aws_ecs_service.ui.name
        forceNewDeployment = true
      }
    }]
  })

  tags = {
    Name = "ne-triage-poc-ui-restart"
  }
}

data "aws_iam_policy_document" "ui_restart_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com", "ssm.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "ui_restart" {
  count              = var.enable_frontend_rds ? 1 : 0
  name               = "ne-triage-poc-ui-restart"
  description        = "EventBridge/SSM role that restarts the UI service after DB secret rotation."
  assume_role_policy = data.aws_iam_policy_document.ui_restart_assume.json
}

data "aws_iam_policy_document" "ui_restart" {
  count = var.enable_frontend_rds ? 1 : 0

  statement {
    sid       = "StartRestartAutomation"
    actions   = ["ssm:StartAutomationExecution"]
    resources = ["arn:aws:ssm:eu-west-2:${data.aws_caller_identity.current.account_id}:automation-definition/${aws_ssm_document.ui_restart[0].name}:*"]
  }

  statement {
    sid       = "RestartUiService"
    actions   = ["ecs:UpdateService"]
    resources = [aws_ecs_service.ui.id]
  }

  statement {
    sid       = "PassSelfToAutomation"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.ui_restart[0].arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ssm.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "ui_restart" {
  count  = var.enable_frontend_rds ? 1 : 0
  name   = "ne-triage-poc-ui-restart"
  role   = aws_iam_role.ui_restart[0].id
  policy = data.aws_iam_policy_document.ui_restart[0].json
}

resource "aws_cloudwatch_event_rule" "db_secret_rotated" {
  count       = var.enable_frontend_rds ? 1 : 0
  name        = "ne-triage-poc-db-secret-rotated"
  description = "The frontend database password changed (rotation or manual). Restarts the UI so it uses the new password."

  event_pattern = jsonencode({
    source        = ["aws.secretsmanager"]
    "detail-type" = ["Secret Label Updated"]
    detail = {
      name         = [data.aws_secretsmanager_secret.frontend_rds_master[0].name]
      labelUpdated = ["AWSCURRENT"]
    }
  })

  tags = {
    Name = "ne-triage-poc-db-secret-rotated"
  }
}

resource "aws_cloudwatch_event_target" "db_secret_rotated_restart" {
  count    = var.enable_frontend_rds ? 1 : 0
  rule     = aws_cloudwatch_event_rule.db_secret_rotated[0].name
  arn      = "arn:aws:ssm:eu-west-2:${data.aws_caller_identity.current.account_id}:automation-definition/${aws_ssm_document.ui_restart[0].name}:$DEFAULT"
  role_arn = aws_iam_role.ui_restart[0].arn
  input    = jsonencode({ AutomationAssumeRole = [aws_iam_role.ui_restart[0].arn] })
}

resource "aws_cloudwatch_event_target" "db_secret_rotated_email" {
  count = var.enable_frontend_rds ? 1 : 0
  rule  = aws_cloudwatch_event_rule.db_secret_rotated[0].name
  arn   = aws_sns_topic.alerts.arn

  input_transformer {
    input_paths = {
      time = "$.time"
    }
    input_template = "\"NE Triage DB password rotated at <time>. The UI service is being restarted automatically to pick it up; check ECS service ne-triage-poc-ui is stable.\""
  }
}
