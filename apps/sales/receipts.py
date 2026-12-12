import re
import unicodedata

from django.utils import timezone


def shop_receipt_prefix(name):
	normalized = unicodedata.normalize("NFKD", name)
	ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
	words = re.findall(r"[A-Za-z0-9]+", ascii_name.upper())
	if not words:
		return "SHOP"
	if len(words) > 1:
		return "".join(word[0] for word in words)[:12]
	return words[0][:4]


def issue_receipt_number(shop):
	sequence = shop.next_receipt_sequence
	shop.next_receipt_sequence = sequence + 1
	shop.save(update_fields=["next_receipt_sequence"])
	return (
		f"{shop_receipt_prefix(shop.name)}-"
		f"{timezone.localdate():%Y%m%d}-{sequence:06d}"
	)
