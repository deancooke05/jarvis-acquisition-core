from __future__ import annotations

import re
from decimal import Decimal

from .enums import Condition, EvidenceSource, VendorLockStatus
from .knowledge import KnowledgeBase
from .schemas import ListingInput, ParsedComponent, ParsedEvidence, ParsedListing, SearchProfile
from .security import html_to_text

_REVISION = re.compile(r"(?i)(?:rev(?:ision)?\s*[:.]?\s*|REV\s*:\s*)([12](?:\.\d{1,2})?)")
_RAM_TOTAL = re.compile(r"(?i)\b(16|32|64|96|128|192|256|384|512|768|1024)\s*GB\b")
_RAM_MODULES = re.compile(r"(?i)\b(\d{1,2})\s*[x×]\s*(8|16|32|64|128)\s*GB\b")
_RAM_SPEED = re.compile(r"(?i)\b(?:DDR4[- ]?)?(2133|2400|2666|2933|3200)\s*(?:MHz)?\b")
_RAM_PART = re.compile(r"(?i)\b((?:M393|HMA|MTA)[A-Z0-9-]{5,})\b")
_PSU_WATTAGE = re.compile(r"(?i)\b([5-9]\d{2}|1\d{3})\s*W(?:att)?\b")
_STORAGE_CAPACITY = re.compile(r"(?i)\b(\d+(?:\.\d+)?)\s*(TB|GB)\s+(NVMe|SSD|HDD)\b")
_BAY_COUNT = re.compile(r"(?i)\b(\d{1,2})[- ]?(?:bay|drive bays?)\b")
_CADDY_COUNT = re.compile(
    r"(?i)\b(\d{1,2})\s*[x×]?\s*(?:drive|HDD|SSD)?\s*(?:cadd(?:y|ies)|trays?)\b"
)
_GPU_LENGTH = re.compile(r"(?i)\b(\d{2,3}(?:\.\d+)?)\s*mm\s*(?:long|length)?\b")
_WORKING = re.compile(r"(?i)\b(tested|working|fully functional|posts?|post tested)\b")
_BROKEN = re.compile(r"(?i)\b(parts only|not working|faulty|broken|as-is)\b")
_UNTESTED = re.compile(r"(?i)\buntested\b")
_EXTERNAL_PAYMENT = re.compile(
    r"(?i)\b(bank transfer|crypto only|outside ebay|friends and family|direct payment)\b"
)
_STOCK_PHOTO = re.compile(r"(?i)\b(stock photo|image for illustration|generic image)\b")
_MOQ = re.compile(r"(?i)\bMOQ\s*[:=]?\s*[2-9]\d*|minimum order\b")
_VARIANT = re.compile(r"(?i)\b(heatsink only|cooler only|bracket only|price from|sample price)\b")
_LOCKED = re.compile(r"(?i)\b(vendor locked|PSB locked|Dell locked|HPE locked|Lenovo locked)\b")
_UNLOCKED = re.compile(r"(?i)\b(vendor unlocked|PSB unlocked|not vendor locked|unlocked CPU)\b")
_OEM = re.compile(r"(?i)\b(Dell|HPE|HP Enterprise|Lenovo)\b")
_ES_QS = re.compile(r"(?i)\b(?:ES|QS|engineering sample|qualification sample)\b")


def _source_for_match(match: re.Match[str], title_length: int) -> EvidenceSource:
    return EvidenceSource.TITLE if match.start() < title_length else EvidenceSource.DESCRIPTION


def parse_listing(
    listing: ListingInput,
    profile: SearchProfile,
    knowledge: KnowledgeBase,
) -> ParsedListing:
    description = html_to_text(listing.raw_description)
    combined = f"{listing.title}\n{description}"
    title_length = len(listing.title) + 1
    components: list[ParsedComponent] = []
    evidence: list[ParsedEvidence] = []
    risks: set[str] = set()
    detected: set[str] = set()
    hard_facts: dict[str, object] = {}
    declared_identities: set[tuple[str, str | None]] = set()

    for declared in listing.included_components:
        normalized_model = declared.model.casefold() if declared.model else None
        declared_identities.add((declared.category.casefold(), normalized_model))
        components.append(
            ParsedComponent(
                category=declared.category.casefold(),
                manufacturer=declared.manufacturer,
                model=declared.model,
                revision=declared.revision,
                part_number=declared.part_number,
                quantity=declared.quantity,
                confidence=declared.confidence,
                source=EvidenceSource.HUMAN_DECLARED.value,
                specifications=declared.specifications,
                disposition=declared.disposition,
                conservative_value_gbp=declared.conservative_value_gbp,
                optimistic_value_gbp=declared.optimistic_value_gbp,
            )
        )
        evidence.append(
            ParsedEvidence(
                field_name=f"component.{declared.category.casefold()}.declared",
                value={
                    "manufacturer": declared.manufacturer,
                    "model": declared.model,
                    "revision": declared.revision,
                    "part_number": declared.part_number,
                    "quantity": declared.quantity,
                    "disposition": declared.disposition.value,
                },
                source=EvidenceSource.HUMAN_DECLARED.value,
                confidence=declared.confidence,
                notes="Explicitly supplied with the imported listing; not independently verified.",
            )
        )

    for component_pattern in knowledge.component_patterns:
        for match in component_pattern.regex.finditer(combined):
            source = _source_for_match(match, title_length)
            values = component_pattern.values
            model = str(values.get("model")) if values.get("model") else None
            normalized_model = model.casefold() if model else None
            if any(
                category == component_pattern.category.casefold()
                and (declared_model is None or declared_model == normalized_model)
                for category, declared_model in declared_identities
            ):
                continue
            key = f"{component_pattern.category}:{model}:{match.group(0).casefold()}"
            if key in detected:
                continue
            detected.add(key)
            specifications = {
                key: value
                for key, value in values.items()
                if key not in {"manufacturer", "model", "revision", "part_number"}
            }
            components.append(
                ParsedComponent(
                    category=component_pattern.category,
                    manufacturer=values.get("manufacturer"),
                    model=model,
                    revision=values.get("revision"),
                    part_number=values.get("part_number"),
                    confidence=0.92 if source == EvidenceSource.TITLE else 0.78,
                    source=source.value,
                    specifications=specifications,
                )
            )
            evidence.append(
                ParsedEvidence(
                    field_name=f"component.{component_pattern.category}.model",
                    value={"model": model, "matched_text": match.group(0)},
                    source=source.value,
                    confidence=0.92 if source == EvidenceSource.TITLE else 0.78,
                )
            )

    ram_part_match = _RAM_PART.search(combined)
    ram_manufacturer_match = re.search(r"(?i)\b(Samsung|Micron|SK Hynix|Hynix)\b", combined)

    revision_match = _REVISION.search(combined)
    if revision_match:
        revision = revision_match.group(1)
        source = _source_for_match(revision_match, title_length)
        confidence = 0.9 if "REV:" in revision_match.group(0).upper() else 0.82
        hard_facts["revision"] = revision
        evidence.append(
            ParsedEvidence(
                field_name="revision",
                value={"value": revision},
                source=source.value,
                confidence=confidence,
                notes="Text evidence; a PCB photo or human verification is stronger.",
            )
        )
        for component in components:
            if component.category == "motherboard" and component.model == "H11SSL-i":
                component.revision = revision
    elif any(component.model == "H11SSL-i" for component in components):
        risks.add("REVISION_UNKNOWN")

    ram_module_match = _RAM_MODULES.search(combined)
    ram_total_match = _RAM_TOTAL.search(combined)
    if (ram_module_match or ram_total_match) and not any(
        category == "ram" for category, _model in declared_identities
    ):
        if ram_module_match:
            count = int(ram_module_match.group(1))
            per_module = int(ram_module_match.group(2))
            total = count * per_module
        else:
            count = None
            per_module = None
            total = int(ram_total_match.group(1)) if ram_total_match else 0
        speed_match = _RAM_SPEED.search(combined)
        is_ecc = bool(re.search(r"(?i)\bECC\b", combined))
        dimm_type_match = re.search(r"(?i)\b(LRDIMM|RDIMM|UDIMM)\b", combined)
        components.append(
            ParsedComponent(
                category="ram",
                manufacturer=ram_manufacturer_match.group(1) if ram_manufacturer_match else None,
                model=None,
                part_number=ram_part_match.group(1).upper() if ram_part_match else None,
                confidence=0.75,
                source=EvidenceSource.DESCRIPTION.value,
                specifications={
                    "total_capacity_gb": total,
                    "module_count": count,
                    "capacity_per_module_gb": per_module,
                    "ddr_generation": "DDR4" if "DDR4" in combined.upper() else None,
                    "speed_mhz": int(speed_match.group(1)) if speed_match else None,
                    "ecc": is_ecc,
                    "dimm_type": dimm_type_match.group(1).upper() if dimm_type_match else None,
                },
            )
        )
        evidence.append(
            ParsedEvidence(
                field_name="ram.capacity",
                value={"total_capacity_gb": total, "module_count": count},
                source=EvidenceSource.DESCRIPTION.value,
                confidence=0.75,
            )
        )

    wattage_match = _PSU_WATTAGE.search(combined)
    storage_match = _STORAGE_CAPACITY.search(combined)
    bay_match = _BAY_COUNT.search(combined)
    caddy_match = _CADDY_COUNT.search(combined)
    gpu_length_match = _GPU_LENGTH.search(combined)
    for component in components:
        specifications = dict(component.specifications)
        if component.category == "psu":
            if wattage_match:
                specifications["wattage"] = int(wattage_match.group(1))
            specifications["eps_connectors_mentioned"] = bool(
                re.search(r"(?i)\bEPS(?:12V)?\b", combined)
            )
            specifications["pcie_connectors_mentioned"] = bool(
                re.search(r"(?i)\bPCIe\s+(?:power\s+)?connectors?\b", combined)
            )
        elif component.category == "storage" and storage_match:
            specifications.update(
                capacity_value=storage_match.group(1),
                capacity_unit=storage_match.group(2).upper(),
                interface_or_type=storage_match.group(3).upper(),
            )
        elif component.category in {"chassis", "complete_server"}:
            if bay_match:
                specifications["drive_bays"] = int(bay_match.group(1))
            specifications["hot_swap_mentioned"] = bool(re.search(r"(?i)\bhot[- ]swap\b", combined))
            specifications["full_height_pcie_mentioned"] = bool(
                re.search(r"(?i)\bfull[- ]height\s+PCIe\b", combined)
            )
        elif component.category == "drive_caddy" and caddy_match:
            component.quantity = int(caddy_match.group(1))
        elif component.category == "gpu":
            if gpu_length_match:
                specifications["length_mm"] = float(gpu_length_match.group(1))
            if re.search(r"(?i)\bblower\b", combined):
                specifications["cooling_type"] = "blower"
            connectors = sorted(set(re.findall(r"(?i)\b(?:6|8|12|16)[- ]?pin\b", combined)))
            if connectors:
                specifications["power_connectors"] = connectors
        elif component.category == "nic":
            if re.search(r"(?i)\bSFP\+", combined):
                specifications["link_type"] = "SFP+"
            elif re.search(r"(?i)\bRJ45\b", combined):
                specifications["link_type"] = "RJ45"
        elif component.category == "hba" and re.search(r"(?i)\bIT\s*mode\b", combined):
            specifications["firmware_mode"] = "IT"
        elif component.category == "backplane":
            version_match = re.search(r"(?i)\bSAS([23])\b", combined)
            if version_match:
                specifications["sas_generation"] = int(version_match.group(1))
        component.specifications = specifications

    for component in components:
        for field_name, value in component.specifications.items():
            if value is None or value is False or value == [] or value == {}:
                continue
            evidence.append(
                ParsedEvidence(
                    field_name=f"component.{component.category}.{field_name}",
                    value={"value": value},
                    source=component.source,
                    confidence=component.confidence,
                )
            )

    if _WORKING.search(combined) and not _BROKEN.search(combined):
        hard_facts["working_condition"] = True
        evidence.append(
            ParsedEvidence(
                field_name="working_condition",
                value={"value": True},
                source=EvidenceSource.DESCRIPTION.value,
                confidence=0.72,
            )
        )
    elif _BROKEN.search(combined) or listing.condition == Condition.PARTS:
        hard_facts["working_condition"] = False
        risks.add("BROKEN_OR_PARTS")
    else:
        risks.add("NO_TESTING_EVIDENCE")
        if _UNTESTED.search(combined):
            detected.add("untested")

    if _LOCKED.search(combined):
        vendor_lock = VendorLockStatus.LIKELY_LOCKED
        risks.add("VENDOR_LOCK_RISK")
    elif _UNLOCKED.search(combined):
        vendor_lock = VendorLockStatus.LIKELY_UNLOCKED
        evidence.append(
            ParsedEvidence(
                field_name="vendor_lock_status",
                value={"value": vendor_lock.value},
                source=EvidenceSource.DESCRIPTION.value,
                confidence=0.65,
                notes="Seller listing claim; confirmation remains seller/listing specific.",
            )
        )
    elif any(component.category == "cpu" for component in components):
        vendor_lock = VendorLockStatus.UNKNOWN
        risks.add("VENDOR_LOCK_UNKNOWN")
        if _OEM.search(combined):
            risks.add("OEM_CPU_VENDOR_LOCK_CAUTION")
    else:
        vendor_lock = VendorLockStatus.UNKNOWN

    if _ES_QS.search(combined):
        risks.add("ES_QS_SILICON")
    if _EXTERNAL_PAYMENT.search(combined):
        risks.add("EXTERNAL_PAYMENT_REQUEST")
    if _STOCK_PHOTO.search(combined):
        risks.add("STOCK_PHOTOS_ONLY")
    if _MOQ.search(combined):
        risks.add("MOQ")
    if _VARIANT.search(combined):
        risks.add("VARIANT_PRICE_CONFUSION")
    if listing.shipping_cost is None and not listing.shipping_explicit_free:
        risks.add("SHIPPING_UNKNOWN")
    if listing.condition == Condition.UNKNOWN:
        risks.add("CONDITION_UNKNOWN")
    if listing.item_price is not None and listing.item_price < Decimal("15"):
        risks.add("SUSPICIOUSLY_LOW_PRICE")
    seller = listing.seller
    if seller.feedback_count is not None and seller.feedback_count < 5:
        risks.add("VERY_NEW_SELLER")
    elif seller.feedback_count is not None and seller.feedback_count < 25:
        risks.add("LOW_FEEDBACK")
    if listing.returns and "no return" in listing.returns.casefold():
        risks.add("NO_RETURNS")

    lower = combined.casefold()
    for term in profile.bonus_terms + profile.negative_terms + profile.reject_terms:
        if term.casefold() in lower:
            detected.add(term)

    return ParsedListing(
        components=components,
        evidence=evidence,
        risk_flags=sorted(risks),
        detected_terms=sorted(detected),
        vendor_lock_status=vendor_lock,
        hard_facts=hard_facts,
    )
