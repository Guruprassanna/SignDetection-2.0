"""Optional AWS CloudWatch custom metrics helper for SILEXA."""

import os
import threading
from typing import Dict, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError


def is_cloudwatch_enabled() -> bool:
    """Return True when CLOUDWATCH_ENABLED=true is set."""
    return os.getenv("CLOUDWATCH_ENABLED", "false").strip().lower() == "true"


def get_cloudwatch_namespace() -> str:
    return os.getenv("CLOUDWATCH_NAMESPACE", "SILEXA/Application").strip() or "SILEXA/Application"


def _create_cloudwatch_client():
    region = os.getenv("AWS_REGION", "us-east-1").strip()
    if not region or region.lower() == "global":
        region = "us-east-1"

    access_key = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    session_token = os.getenv("AWS_SESSION_TOKEN", "").strip() or None

    if access_key and secret_key:
        return boto3.client(
            "cloudwatch",
            region_name=region,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            aws_session_token=session_token,
        )
    return boto3.client("cloudwatch", region_name=region)


def _send_metric_sync(
    metric_name: str,
    value: float,
    unit: str,
    dimensions: Optional[Dict[str, str]],
) -> bool:
    try:
        client = _create_cloudwatch_client()
        metric_datum = {
            "MetricName": metric_name,
            "Value": float(value),
            "Unit": unit,
        }
        if dimensions:
            metric_datum["Dimensions"] = [
                {"Name": str(k), "Value": str(v)} for k, v in dimensions.items()
            ]
        client.put_metric_data(
            Namespace=get_cloudwatch_namespace(),
            MetricData=[metric_datum],
        )
        return True
    except (ClientError, BotoCoreError, Exception):
        return False


def emit_metric(
    metric_name: str,
    value: float = 1.0,
    unit: str = "Count",
    dimensions: Optional[Dict[str, str]] = None,
    async_send: bool = True,
) -> bool:
    """Emit a custom metric to AWS CloudWatch when enabled; safe no-op otherwise."""
    if not is_cloudwatch_enabled():
        return False

    if not async_send:
        return _send_metric_sync(metric_name, value, unit, dimensions)

    thread = threading.Thread(
        target=_send_metric_sync,
        args=(metric_name, value, unit, dimensions),
        daemon=True,
    )
    thread.start()
    return True
