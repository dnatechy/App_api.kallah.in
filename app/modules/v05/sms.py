"""Optional DEV SMS delivery. Credentials come only from server configuration."""
import os
import re

from app.core.errors import ApiError


def selected(number):
    if os.environ.get("KALLAH_V05_SMS") != "sns":
        return False
    # Never silently downgrade to the Admin path when SMS is enabled.
    allowed = {n.strip() for n in os.environ.get("KALLAH_V05_SMS_TEST_MOBILES", "").split(",")}
    if number not in allowed:
        raise ApiError(403, "SMS_DISABLED", "Mobile is not enrolled for DEV SMS")
    return True


def deliver(number, code):
    import boto3
    from botocore.config import Config
    env = os.environ
    template = env.get("KALLAH_V05_SMS_TEXT", "")
    sender = env.get("KALLAH_V05_SMS_SENDER", "")
    entity = env.get("KALLAH_V05_SMS_ENTITY_ID", "")
    template_id = env.get("KALLAH_V05_SMS_TEMPLATE_ID", "")
    if (template.count("{otp}") != 1 or not re.fullmatch("[A-Za-z]{6}", sender)
            or not entity.isdigit() or not template_id.isdigit()
            or not re.fullmatch("[6-9][0-9]{9}", number) or not re.fullmatch("[0-9]{6}", code)):
        raise ApiError(503, "SMS_CONFIG", "Check the registered DEV SMS settings")
    attrs = {"AWS.SNS.SMS.SMSType": "Transactional", "AWS.SNS.SMS.SenderID": sender,
             "AWS.MM.SMS.EntityId": entity, "AWS.MM.SMS.TemplateId": template_id}
    try:
        client = boto3.client("sns", region_name="ap-south-1",
                              config=Config(connect_timeout=3, read_timeout=5,
                                            retries={"total_max_attempts": 1}))
        result = client.publish(PhoneNumber="+91" + number,
                                Message=template.replace("{otp}", code),
                                MessageAttributes={k: {"DataType": "String", "StringValue": v}
                                                   for k, v in attrs.items()})
        if not result.get("MessageId"):
            raise ValueError()
    except Exception:
        raise ApiError(503, "SMS_DELIVERY", "Could not send a code. Request another later.") from None
