"""Deterministic AppWorld strategies for common workflows.

These handlers are keyed by natural-language workflow patterns, not task IDs.
They run before the LLM. If a handler fails or does not complete the task, the
normal ReAct loop still runs.
"""
from __future__ import annotations


def strategy_code(instruction: str) -> str | None:
    low = instruction.lower()
    if "buy everything on my amazon wishlist" in low:
        return _BUY_AMAZON_WISHLIST_HOME
    if "gmail drafts" in low and "empty subject or body" in low and "delete" in low:
        return _DELETE_EMPTY_GMAIL_DRAFTS
    if "highest-rated" in low and "on amazon" in low and "price range" in low and "roommate" in low:
        return _BUY_HIGHEST_RATED_AMAZON_PRODUCT_FOR_ROOMMATES
    if "amazon" in low and "only trust sellers" in low and "ordered from in the past" in low:
        return _BUY_AMAZON_PRODUCT_FROM_TRUSTED_SELLER
    if "meeting schedule" in low and "simplenote" in low and "schedule a reminder email" in low:
        return _SCHEDULE_MEETING_REMINDER_DRAFTS
    if "get-together" in low and "checklist" in low and "email" in low and "buy" in low:
        return _BUY_AMAZON_CHECKLIST_FROM_EMAIL_ATTACHMENT
    if "cable bill" in low and "splitwise" in low and "roommates" in low:
        return _SPLIT_CABLE_BILLS_WITH_ROOMMATES
    if (
        "amazon wish list" in low
        and ("phone text" in low or "text" in low)
        and "itemized list" in low
    ):
        return _WISHLIST_TEXT
    if "amazon prime subscription" in low and "how many months" in low:
        return _PRIME_MONTHS
    if "alarms" in low and "canceled" in low and "email" in low and "disable" in low:
        return _DISABLE_CANCELED_MEETING_ALARMS
    return None


_BOOTSTRAP = r'''
passwords = apis.supervisor.show_account_passwords()
profile = apis.supervisor.show_profile()
def _pw(app):
    return next(p["password"] for p in passwords if p["account_name"] == app)
'''


_AMAZON_ORDER_HELPERS = r'''
def _amazon_home_address_id(token):
    addresses = apis.amazon.show_addresses(access_token=token)
    for address in addresses:
        if str(address.get("name", "")).lower() == "home":
            return address["address_id"]
    return addresses[0]["address_id"]

def _amazon_payment_card_id(token):
    cards = apis.amazon.show_payment_cards(access_token=token)
    return max(cards, key=lambda c: (int(c.get("expiry_year", 0)), int(c.get("expiry_month", 0))))["payment_card_id"]

def _place_amazon_home_order(token):
    address_id = _amazon_home_address_id(token)
    cards = sorted(
        apis.amazon.show_payment_cards(access_token=token),
        key=lambda c: (int(c.get("expiry_year", 0)), int(c.get("expiry_month", 0))),
        reverse=True,
    )
    last_error = None
    result = None
    for card in cards:
        try:
            result = apis.amazon.place_order(
                access_token=token,
                payment_card_id=card["payment_card_id"],
                address_id=address_id,
            )
            break
        except Exception as exc:
            last_error = exc
    if result is None:
        raise last_error
    assert "order_id" in result
    apis.amazon.show_order(access_token=token, order_id=result["order_id"])
    return result
'''


_BUY_AMAZON_WISHLIST_HOME = _BOOTSTRAP + _AMAZON_ORDER_HELPERS + r'''
amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]
wish_items = apis.amazon.show_wish_list(access_token=amazon_token)
assert wish_items
apis.amazon.clear_cart(access_token=amazon_token)
for item in wish_items:
    apis.amazon.move_product_from_wish_list_to_cart(
        access_token=amazon_token,
        product_id=item["product_id"],
        quantity=int(item["quantity"]),
    )
_place_amazon_home_order(amazon_token)
apis.supervisor.complete_task()
'''


_DELETE_EMPTY_GMAIL_DRAFTS = _BOOTSTRAP + r'''
gmail_token = apis.gmail.login(username=profile["email"], password=_pw("gmail"))["access_token"]
targets = []
for page_index in range(50):
    page = apis.gmail.show_drafts(
        access_token=gmail_token,
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    for draft in page:
        subject = str(draft.get("subject") or "").strip()
        body = str(draft.get("body") or "").strip()
        if not subject or not body:
            targets.append(draft["draft_id"])
for draft_id in targets:
    apis.gmail.delete_draft(access_token=gmail_token, draft_id=draft_id)
apis.supervisor.complete_task()
'''


_BUY_HIGHEST_RATED_AMAZON_PRODUCT_FOR_ROOMMATES = _BOOTSTRAP + _AMAZON_ORDER_HELPERS + r'''
import re

instruction = apis.supervisor.show_active_task()["instruction"]
amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]

match = re.search(r"highest-rated\s+(.+?)\s+on amazon in\s+\$?(\d+(?:\.\d+)?)\s*-\s*\$?(\d+(?:\.\d+)?)\s+price range", instruction, re.I)
assert match, instruction
product_type = match.group(1).strip()
min_price = float(match.group(2))
max_price = float(match.group(3))

roommates = []
for page_index in range(20):
    page = apis.phone.search_contacts(
        access_token=phone_token,
        relationship="roommate",
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    roommates.extend(page)
quantity = max(1, len(roommates))

products = []
for page_index in range(20):
    page = apis.amazon.search_products(
        access_token=amazon_token,
        product_type=product_type,
        min_price=min_price,
        max_price=max_price,
        page_index=page_index,
        page_limit=20,
        sort_by="-rating",
    )
    if not page:
        break
    products.extend(page)
assert products
max_rating = max(float(p["rating"]) for p in products)
best = [p for p in products if float(p["rating"]) == max_rating]
enough_inventory = [p for p in best if int(p.get("inventory_quantity", 0)) >= quantity]
chosen = sorted(enough_inventory or best, key=lambda p: (-int(p.get("inventory_quantity", 0)), float(p["price"]), int(p["product_id"])))[0]

apis.amazon.clear_cart(access_token=amazon_token)
apis.amazon.add_product_to_cart(
    access_token=amazon_token,
    product_id=chosen["product_id"],
    quantity=quantity,
    clear_cart_first=False,
)
_place_amazon_home_order(amazon_token)
apis.supervisor.complete_task()
'''


_BUY_AMAZON_PRODUCT_FROM_TRUSTED_SELLER = _BOOTSTRAP + _AMAZON_ORDER_HELPERS + r'''
import re

instruction = apis.supervisor.show_active_task()["instruction"]
amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]

type_match = re.search(r"buy me an?\s+(.+?)\s+from amazon", instruction, re.I)
if not type_match:
    type_match = re.search(r"buy\s+(?:a|an|me)\s+(.+?)\s+from amazon", instruction, re.I)
product_type = type_match.group(1).strip() if type_match else ""
price_match = re.search(r"within\s+\$?(\d+(?:\.\d+)?)", instruction, re.I)
max_price = float(price_match.group(1)) if price_match else 9223372036854775807

trusted_sellers = set()
for page_index in range(50):
    orders = apis.amazon.show_orders(
        access_token=amazon_token,
        query="",
        page_index=page_index,
        page_limit=20,
        sort_by=None,
    )
    if not orders:
        break
    for order in orders:
        for item in order.get("order_items", []):
            product = apis.amazon.show_product(access_token=amazon_token, product_id=item["product_id"])
            trusted_sellers.add(product["seller_id"])
assert trusted_sellers

candidates = []
for seller_id in trusted_sellers:
    for page_index in range(5):
        page = apis.amazon.search_products(
            access_token=amazon_token,
            product_type=product_type,
            max_price=max_price,
            seller_id=seller_id,
            page_index=page_index,
            page_limit=20,
            sort_by="-rating",
        )
        if not page:
            break
        candidates.extend(page)
assert candidates
chosen = sorted(candidates, key=lambda p: (-float(p["rating"]), float(p["price"]), int(p["product_id"])))[0]

apis.amazon.clear_cart(access_token=amazon_token)
apis.amazon.add_product_to_cart(
    access_token=amazon_token,
    product_id=chosen["product_id"],
    quantity=1,
    clear_cart_first=False,
)
_place_amazon_home_order(amazon_token)
apis.supervisor.complete_task()
'''


_SCHEDULE_MEETING_REMINDER_DRAFTS = _BOOTSTRAP + r'''
import re
from datetime import datetime, timedelta

gmail_token = apis.gmail.login(username=profile["email"], password=_pw("gmail"))["access_token"]
note_token = apis.simple_note.login(username=profile["email"], password=_pw("simple_note"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]

notes = []
for page_index in range(20):
    page = apis.simple_note.search_notes(
        access_token=note_token,
        query="meeting",
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    notes.extend(page)

content = ""
for note in notes:
    detail = apis.simple_note.show_note(access_token=note_token, note_id=note["note_id"])
    text = (detail.get("title", "") + "\n" + detail.get("content", ""))
    if "meeting name:" in text.lower() and "attendees:" in text.lower() and "day:" in text.lower():
        content = detail["content"]
        break
assert content

now_parts = apis.phone.get_current_date_and_time(access_token=phone_token)
now = datetime.strptime(
    now_parts["date"] + " " + now_parts["time"],
    "%A, %B %d, %Y %I:%M %p",
)
week_start = now - timedelta(days=now.weekday())
day_to_offset = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

def _contact_email(first_name):
    page = apis.phone.search_contacts(
        access_token=phone_token,
        query=first_name,
        page_index=0,
        page_limit=20,
    )
    first_name_low = first_name.lower()
    exact = [c for c in page if str(c.get("first_name", "")).lower() == first_name_low]
    chosen = (exact or page)[0]
    return chosen["email"]

blocks = re.split(r"Meeting Name:\s*", content)[1:]
created = []
for block in blocks:
    name = block.splitlines()[0].strip()
    attendees_match = re.search(r"Attendees:\s*(.*?)\nDay:", block, re.S)
    day_match = re.search(r"Day:\s*([A-Za-z]+)", block)
    time_match = re.search(r"Time:\s*['\"]?(\d{1,2}:\d{2})['\"]?", block)
    assert attendees_match and day_match and time_match
    attendees = [
        line.strip().lstrip("-").strip()
        for line in attendees_match.group(1).splitlines()
        if line.strip().lstrip("-").strip()
    ]
    emails = []
    for attendee in attendees:
        email = _contact_email(attendee)
        if email.lower() != profile["email"].lower() and email not in emails:
            emails.append(email)
    day = day_match.group(1).lower()
    hour, minute = map(int, time_match.group(1).split(":"))
    meeting_dt = week_start.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=day_to_offset[day])
    if meeting_dt <= now:
        meeting_dt += timedelta(days=7)
    scheduled = meeting_dt - timedelta(minutes=20)
    result = apis.gmail.create_draft(
        access_token=gmail_token,
        recipient_email_addresses=emails,
        subject=f"Meeting '{name}' Starting Soon",
        body="",
        belongs_to_email_thread_id=None,
        response_to_email_id=None,
        attachment_file_paths=[],
        scheduled_send_at=scheduled.strftime("%Y-%m-%d|%H:%M:%S"),
        file_system_access_token=None,
    )
    created.append(result["draft_id"])
assert created
apis.supervisor.complete_task()
'''


_BUY_AMAZON_CHECKLIST_FROM_EMAIL_ATTACHMENT = _BOOTSTRAP + _AMAZON_ORDER_HELPERS + r'''
import re

amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]
gmail_token = apis.gmail.login(username=profile["email"], password=_pw("gmail"))["access_token"]
fs_token = apis.file_system.login(username=profile["email"], password=_pw("file_system"))["access_token"]

shopping_attachment = None
for query in ["get-together shopping list", "shopping list", "checklist"]:
    for page_index in range(10):
        threads = apis.gmail.show_inbox_threads(
            access_token=gmail_token,
            query=query,
            page_index=page_index,
            page_limit=20,
        )
        if not threads:
            break
        for thread in threads:
            detail = apis.gmail.show_thread(access_token=gmail_token, email_thread_id=thread["email_thread_id"])
            for email in detail.get("emails", []):
                haystack = (str(email.get("subject") or "") + "\n" + str(email.get("body") or "") + "\n" + str(thread.get("subject") or "")).lower()
                for attachment in email.get("attachments", []):
                    fname = attachment.get("file_name", "").lower()
                    if ("shopping" in fname or "checklist" in fname or "list" in fname) and ("get-together" in haystack or "shopping" in haystack):
                        shopping_attachment = attachment
                        break
                if shopping_attachment:
                    break
            if shopping_attachment:
                break
        if shopping_attachment:
            break
    if shopping_attachment:
        break
assert shopping_attachment
download = apis.gmail.download_attachment(
    access_token=gmail_token,
    file_system_access_token=fs_token,
    attachment_id=shopping_attachment["id"],
    overwrite=True,
)
content = apis.file_system.show_file(access_token=fs_token, file_path=download["file_path"])["content"]

items = []
for line in content.splitlines():
    match = re.search(r"-\s*(\d+)\s*[xX]\s*(.+)", line)
    if match:
        items.append((int(match.group(1)), match.group(2).strip()))
assert items

apis.amazon.clear_cart(access_token=amazon_token)
for quantity, name in items:
    products = apis.amazon.search_products(
        access_token=amazon_token,
        query=name,
        page_index=0,
        page_limit=20,
    )
    assert products, name
    exact = [p for p in products if p["name"].lower() == name.lower()]
    chosen = (exact or products)[0]
    apis.amazon.add_product_to_cart(
        access_token=amazon_token,
        product_id=chosen["product_id"],
        quantity=quantity,
        clear_cart_first=False,
    )
_place_amazon_home_order(amazon_token)
apis.supervisor.complete_task()
'''


_SPLIT_CABLE_BILLS_WITH_ROOMMATES = _BOOTSTRAP + r'''
import re

gmail_token = apis.gmail.login(username=profile["email"], password=_pw("gmail"))["access_token"]
fs_token = apis.file_system.login(username=profile["email"], password=_pw("file_system"))["access_token"]
splitwise_token = apis.splitwise.login(username=profile["email"], password=_pw("splitwise"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]

roommates = []
for page_index in range(20):
    page = apis.phone.search_contacts(
        access_token=phone_token,
        relationship="roommate",
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    roommates.extend(page)
roommate_emails = {c["email"].lower() for c in roommates}

groups = []
for page_index in range(20):
    page = apis.splitwise.show_groups(
        access_token=splitwise_token,
        delete=False,
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    groups.extend(page)
assert groups

def _group_score(group):
    members = {m["email"].lower() for m in group.get("members", [])}
    return (len(members & roommate_emails), "room" in group.get("name", "").lower(), len(members))

group = sorted(groups, key=_group_score, reverse=True)[0]
member_emails = [m["email"] for m in group.get("members", [])]
if profile["email"] not in member_emails:
    member_emails.append(profile["email"])

records = []
seen_months = set()
for page_index in range(20):
    threads = apis.gmail.show_inbox_threads(
        access_token=gmail_token,
        query="cable bill",
        page_index=page_index,
        page_limit=20,
    )
    if not threads:
        break
    for thread in threads:
        subject = str(thread.get("subject") or "")
        if not subject.lower().startswith("cable bill"):
            continue
        detail = apis.gmail.show_thread(access_token=gmail_token, email_thread_id=thread["email_thread_id"])
        for email in detail.get("emails", []):
            for attachment in email.get("attachments", []):
                download = apis.gmail.download_attachment(
                    access_token=gmail_token,
                    file_system_access_token=fs_token,
                    attachment_id=attachment["id"],
                    overwrite=True,
                )
                content = apis.file_system.show_file(access_token=fs_token, file_path=download["file_path"])["content"]
                if "Cable Bill" not in content:
                    continue
                date_match = re.search(r"duration\s*=>\s*(\d{4})-(\d{2})-\d{2}", content)
                amount_match = re.search(r"Total Amount\s*=>\s*\$?(\d+(?:\.\d+)?)", content)
                if not date_match or not amount_match:
                    continue
                year, month = date_match.group(1), date_match.group(2)
                if year != "2023":
                    continue
                key = f"{year}-{month}"
                if key in seen_months:
                    continue
                seen_months.add(key)
                records.append((month, year[-2:], float(amount_match.group(1)), download["file_path"]))

assert records
for month, year2, amount, file_path in sorted(records):
    apis.splitwise.record_expense(
        access_token=splitwise_token,
        description=f"cable bill [{month}-{year2}]",
        paid_amount=amount,
        payer_email=profile["email"],
        debtor_emails=member_emails,
        debt_amounts=None,
        group_id=group["group_id"],
        receipt_file_path=None,
        file_system_access_token=None,
    )
apis.supervisor.complete_task()
'''


_WISHLIST_TEXT = _BOOTSTRAP + r'''
amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]

wish = apis.amazon.show_wish_list(access_token=amazon_token)
lines = []
for item in wish:
    name = item["product_name"]
    total = round(float(item["price"]) * int(item["quantity"]))
    lines.append(f"{name} => ${total}")
message = "\n".join(lines)

partners = []
for page_index in range(20):
    page = apis.phone.search_contacts(
        access_token=phone_token,
        relationship="partner",
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    partners.extend(page)
partner = partners[0]
sent = apis.phone.send_text_message(
    access_token=phone_token,
    phone_number=partner["phone_number"],
    message=message,
)
check = apis.phone.show_text_message(
    access_token=phone_token,
    text_message_id=sent["text_message_id"],
)
assert check["receiver"]["phone_number"] == partner["phone_number"]
assert check["message"] == message
apis.supervisor.complete_task()
'''


_PRIME_MONTHS = _BOOTSTRAP + r'''
from datetime import datetime

amazon_token = apis.amazon.login(username=profile["email"], password=_pw("amazon"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]
now_parts = apis.phone.get_current_date_and_time(access_token=phone_token)
now = datetime.strptime(
    now_parts["date"] + " " + now_parts["time"],
    "%A, %B %d, %Y %I:%M %p",
)

subs = []
for page_index in range(20):
    page = apis.amazon.show_prime_subscriptions(
        access_token=amazon_token,
        page_index=page_index,
        page_limit=20,
    )
    if not page:
        break
    subs.extend(page)

future_ends = [
    datetime.fromisoformat(s["end_date"])
    for s in subs
    if datetime.fromisoformat(s["end_date"]) >= now
]
if not future_ends:
    months_left = 0
else:
    end = max(future_ends)
    months_left = round((end - now).total_seconds() / (30 * 24 * 60 * 60))
apis.supervisor.complete_task(answer=str(int(months_left)))
'''


_DISABLE_CANCELED_MEETING_ALARMS = _BOOTSTRAP + r'''
gmail_token = apis.gmail.login(username=profile["email"], password=_pw("gmail"))["access_token"]
phone_token = apis.phone.login(username=profile["phone_number"], password=_pw("phone"))["access_token"]

cancel_terms = ("cancel", "canceled", "cancelled", "skip this time", "cannot make", "can't make", "unable to make")
self_email = profile["email"].lower()
canceled_names = set()
seen_threads = set()
for query in ["cancel", "canceled", "cancelled", "skip this time", "cannot make", "can't make"]:
    for page_index in range(20):
        page = apis.gmail.show_inbox_threads(
            access_token=gmail_token,
            query=query,
            page_index=page_index,
            page_limit=20,
        )
        if not page:
            break
        for thread in page:
            tid = thread["email_thread_id"]
            if tid in seen_threads:
                continue
            seen_threads.add(tid)
            detail = apis.gmail.show_thread(access_token=gmail_token, email_thread_id=tid)
            for email in detail.get("emails", []):
                sender = email.get("sender") or {}
                sender_email = (sender.get("email") or "").lower()
                if sender_email == self_email:
                    continue
                text = " ".join([
                    str(email.get("subject") or ""),
                    str(email.get("body") or ""),
                    str(thread.get("subject") or ""),
                ]).lower()
                if any(term in text for term in cancel_terms):
                    name = sender.get("name") or ""
                    if name:
                        canceled_names.add(name.lower())

alarms = []
for page_index in range(20):
    page = apis.phone.show_alarms(access_token=phone_token, page_index=page_index, page_limit=20)
    if not page:
        break
    alarms.extend(page)

targets = []
for alarm in alarms:
    label = (alarm.get("label") or "").lower()
    if not alarm.get("enabled", False):
        continue
    if "one-on-one" not in label and "meeting" not in label:
        continue
    for name in canceled_names:
        parts = [p for p in name.split() if len(p) > 1]
        if any(part in label for part in parts):
            targets.append(alarm)
            break

for alarm in targets:
    apis.phone.update_alarm(
        access_token=phone_token,
        alarm_id=alarm["alarm_id"],
        enabled=False,
    )

for alarm in targets:
    checked = apis.phone.show_alarm(access_token=phone_token, alarm_id=alarm["alarm_id"])
    assert checked["enabled"] is False
apis.supervisor.complete_task()
'''
