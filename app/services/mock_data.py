"""Reproducible, idempotent mock dataset for Phase 1 (Asia/Kolkata relative to tomorrow)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.constants import (
    APP_TIMEZONE,
    ApplianceType,
    Language,
    TechnicianAvailability,
    TimeSlot,
    UrgencyLevel,
    VisitStatus,
    WaitingListPriority,
    WaitingListStatus,
)
from app.database.repositories.mongo_repo import MongoRepository
from app.database.repositories.postgres_repo import PostgresRepository
from app.schemas.mongodb import ExtractedDetailsDocument
from app.schemas.postgres import (
    CustomerCreate,
    ScheduleAllocationCreate,
    TechnicianCreate,
    VisitCreate,
    WaitingListCreate,
)

SEED_NAMESPACE = uuid.UUID("a3f1c8e2-7b4d-4c9a-9e12-5d6f8a1b2c3d")


def _det_uuid(key: str) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, key)


def get_tomorrow_ist(reference_now: datetime | None = None) -> date:
    """Return tomorrow's calendar date in Asia/Kolkata timezone."""
    now_ist = reference_now.astimezone(APP_TIMEZONE) if reference_now else datetime.now(APP_TIMEZONE)
    return (now_ist + timedelta(days=1)).date()


@dataclass(frozen=True)
class SeededVisitSpec:
    key: str
    customer_key: str
    customer_name: str
    phone_number: str
    language: Language
    address: str
    appliance: ApplianceType
    problem_description: str
    landmark: str
    urgency: UrgencyLevel
    time_slot: TimeSlot
    technician_key: str


@dataclass(frozen=True)
class SeededWaitingSpec:
    key: str
    customer_key: str
    customer_name: str
    phone_number: str
    language: Language
    address: str
    appliance: ApplianceType
    preferred_time_slot: TimeSlot
    priority: WaitingListPriority


TECHNICIANS_SPEC: tuple[tuple[str, str, list[str]], ...] = (
    ("tech_rajesh", "Rajesh Verma", [ApplianceType.AC.value, ApplianceType.MICROWAVE.value]),
    ("tech_suresh", "Suresh Nair", [ApplianceType.REFRIGERATOR.value, ApplianceType.WATER_PURIFIER.value]),
    ("tech_vikram", "Vikram Kulkarni", [ApplianceType.WASHING_MACHINE.value, ApplianceType.DISHWASHER.value]),
)

BOOKED_VISITS_SPEC: tuple[SeededVisitSpec, ...] = (
    SeededVisitSpec(
        key="visit_01",
        customer_key="cust_01",
        customer_name="Aarav Sharma",
        phone_number="+919000000101",
        language=Language.ENGLISH,
        address="Flat 302, Green Park Residency, Indiranagar, Bengaluru",
        appliance=ApplianceType.AC,
        problem_description="Split AC blowing warm air and indoor unit dripping water.",
        landmark="Near Indiranagar Metro Station",
        urgency=UrgencyLevel.HIGH,
        time_slot=TimeSlot.SLOT_09_11,
        technician_key="tech_rajesh",
    ),
    SeededVisitSpec(
        key="visit_02",
        customer_key="cust_02",
        customer_name="Priya Deshmukh",
        phone_number="+919000000102",
        language=Language.HINDI,
        address="B-14, Shanti Nagar, Koramangala 4th Block, Bengaluru",
        appliance=ApplianceType.MICROWAVE,
        problem_description="Microwave turntable not rotating and heating is uneven.",
        landmark="Opposite Sony World Signal",
        urgency=UrgencyLevel.LOW,
        time_slot=TimeSlot.SLOT_11_13,
        technician_key="tech_rajesh",
    ),
    SeededVisitSpec(
        key="visit_03",
        customer_key="cust_03",
        customer_name="Rohan Mehta",
        phone_number="+919000000103",
        language=Language.ENGLISH,
        address="House 22, Palm Meadows, Whitefield, Bengaluru",
        appliance=ApplianceType.AC,
        problem_description="Outdoor compressor making loud rattling noise on startup.",
        landmark="Next to Forum Value Mall",
        urgency=UrgencyLevel.MEDIUM,
        time_slot=TimeSlot.SLOT_14_16,
        technician_key="tech_rajesh",
    ),
    SeededVisitSpec(
        key="visit_04",
        customer_key="cust_04",
        customer_name="Sunita Devi",
        phone_number="+919000000104",
        language=Language.HINDI,
        address="45, MG Road Apartments, Shivaji Nagar, Pune",
        appliance=ApplianceType.MICROWAVE,
        problem_description="Touchpad buttons unresponsive and sparks inside cavity.",
        landmark="Near Central Mall",
        urgency=UrgencyLevel.HIGH,
        time_slot=TimeSlot.SLOT_16_18,
        technician_key="tech_rajesh",
    ),
    SeededVisitSpec(
        key="visit_05",
        customer_key="cust_05",
        customer_name="Karthik Iyer",
        phone_number="+919000000105",
        language=Language.ENGLISH,
        address="12B, Lakeview Towers, HSR Layout Sector 2, Bengaluru",
        appliance=ApplianceType.REFRIGERATOR,
        problem_description="Freezer working but lower fridge compartment not cooling.",
        landmark="Behind BDA Complex",
        urgency=UrgencyLevel.HIGH,
        time_slot=TimeSlot.SLOT_09_11,
        technician_key="tech_suresh",
    ),
    SeededVisitSpec(
        key="visit_06",
        customer_key="cust_06",
        customer_name="Ananya Chatterjee",
        phone_number="+919000000106",
        language=Language.ENGLISH,
        address="701, Silver Oak Enclave, Baner, Pune",
        appliance=ApplianceType.WATER_PURIFIER,
        problem_description="RO purifier showing red filter indicator and slow water flow.",
        landmark="Near Balewadi High Street",
        urgency=UrgencyLevel.MEDIUM,
        time_slot=TimeSlot.SLOT_11_13,
        technician_key="tech_suresh",
    ),
    SeededVisitSpec(
        key="visit_07",
        customer_key="cust_07",
        customer_name="Manoj Tiwari",
        phone_number="+919000000107",
        language=Language.HINDI,
        address="Plot 8, Sai Krupa Society, Kothrud, Pune",
        appliance=ApplianceType.REFRIGERATOR,
        problem_description="Door gasket torn causing frost buildup and continuous running.",
        landmark="Near Karve Statue",
        urgency=UrgencyLevel.LOW,
        time_slot=TimeSlot.SLOT_14_16,
        technician_key="tech_suresh",
    ),
    SeededVisitSpec(
        key="visit_08",
        customer_key="cust_08",
        customer_name="Neha Kapoor",
        phone_number="+919000000108",
        language=Language.ENGLISH,
        address="Flat 1104, Prestige Heights, JP Nagar 7th Phase, Bengaluru",
        appliance=ApplianceType.WASHING_MACHINE,
        problem_description="Front-load washer showing E20 drain error and not spinning.",
        landmark="Opposite Brigade Millennium",
        urgency=UrgencyLevel.HIGH,
        time_slot=TimeSlot.SLOT_09_11,
        technician_key="tech_vikram",
    ),
    SeededVisitSpec(
        key="visit_09",
        customer_key="cust_09",
        customer_name="Deepak Joshi",
        phone_number="+919000000109",
        language=Language.HINDI,
        address="19, Gulmohar Colony, Viman Nagar, Pune",
        appliance=ApplianceType.DISHWASHER,
        problem_description="Dishwasher leaking water from bottom door seal mid-cycle.",
        landmark="Near Phoenix Marketcity",
        urgency=UrgencyLevel.MEDIUM,
        time_slot=TimeSlot.SLOT_11_13,
        technician_key="tech_vikram",
    ),
    SeededVisitSpec(
        key="visit_10",
        customer_key="cust_10",
        customer_name="Meera Krishnan",
        phone_number="+919000000110",
        language=Language.ENGLISH,
        address="304, Banyan Tree Residency, Malleswaram, Bengaluru",
        appliance=ApplianceType.WASHING_MACHINE,
        problem_description="Heavy vibration and banging noise during spin cycle.",
        landmark="Near Mantri Square Mall",
        urgency=UrgencyLevel.MEDIUM,
        time_slot=TimeSlot.SLOT_16_18,
        technician_key="tech_vikram",
    ),
)

WAITING_LIST_SPEC: tuple[SeededWaitingSpec, ...] = (
    SeededWaitingSpec(
        key="wait_01",
        customer_key="cust_wait_01",
        customer_name="Siddharth Malhotra",
        phone_number="+919000000201",
        language=Language.ENGLISH,
        address="205, Emerald Court, Bellandur, Bengaluru",
        appliance=ApplianceType.REFRIGERATOR,
        preferred_time_slot=TimeSlot.SLOT_16_18,
        priority=WaitingListPriority.HIGH,
    ),
    SeededWaitingSpec(
        key="wait_02",
        customer_key="cust_wait_02",
        customer_name="Kavita Yadav",
        phone_number="+919000000202",
        language=Language.HINDI,
        address="88, Laxmi Nagar, Wakad, Pune",
        appliance=ApplianceType.WASHING_MACHINE,
        preferred_time_slot=TimeSlot.SLOT_14_16,
        priority=WaitingListPriority.HIGH,
    ),
    SeededWaitingSpec(
        key="wait_03",
        customer_key="cust_wait_03",
        customer_name="Arjun Reddy",
        phone_number="+919000000203",
        language=Language.ENGLISH,
        address="15, Jubilee Enclave, Marathahalli, Bengaluru",
        appliance=ApplianceType.AC,
        preferred_time_slot=TimeSlot.SLOT_09_11,
        priority=WaitingListPriority.MEDIUM,
    ),
    SeededWaitingSpec(
        key="wait_04",
        customer_key="cust_wait_04",
        customer_name="Pooja Saxena",
        phone_number="+919000000204",
        language=Language.HINDI,
        address="512, Lotus Residency, Aundh, Pune",
        appliance=ApplianceType.WATER_PURIFIER,
        preferred_time_slot=TimeSlot.SLOT_16_18,
        priority=WaitingListPriority.LOW,
    ),
)


def seed_postgres_data(
    repo: PostgresRepository,
    target_date: date | None = None,
) -> dict[str, int]:
    """Idempotently seed technicians, customers, 10 visits, 4 waiting entries, and allocations."""
    visit_date = target_date or get_tomorrow_ist()

    tech_ids: dict[str, uuid.UUID] = {}
    for tech_key, name, specs in TECHNICIANS_SPEC:
        tech_id = _det_uuid(tech_key)
        tech = repo.upsert_technician(
            TechnicianCreate(
                technician_id=tech_id,
                name=name,
                specialization=specs,
                availability_status=TechnicianAvailability.AVAILABLE,
            )
        )
        tech_ids[tech_key] = tech.technician_id

    for v in BOOKED_VISITS_SPEC:
        cust_id = _det_uuid(v.customer_key)
        visit_id = _det_uuid(v.key)
        sched_id = _det_uuid(f"sched_{v.key}")

        customer = repo.upsert_customer(
            CustomerCreate(
                customer_id=cust_id,
                name=v.customer_name,
                phone_number=v.phone_number,
                preferred_language=v.language,
                address=v.address,
                do_not_call=False,
            )
        )
        visit = repo.upsert_visit(
            VisitCreate(
                visit_id=visit_id,
                customer_id=customer.customer_id,
                appliance_type=v.appliance.value,
                scheduled_date=visit_date,
                status=VisitStatus.PENDING_CONFIRMATION,
                original_time_slot=v.time_slot,
            )
        )

        # Idempotent schedule allocation: only insert if not already allocated
        if visit.final_schedule is None:
            repo.allocate_slot(
                ScheduleAllocationCreate(
                    schedule_id=sched_id,
                    visit_id=visit.visit_id,
                    technician_id=tech_ids[v.technician_key],
                    scheduled_date=visit_date,
                    time_slot=v.time_slot,
                )
            )

    for w in WAITING_LIST_SPEC:
        cust_id = _det_uuid(w.customer_key)
        wait_id = _det_uuid(w.key)
        customer = repo.upsert_customer(
            CustomerCreate(
                customer_id=cust_id,
                name=w.customer_name,
                phone_number=w.phone_number,
                preferred_language=w.language,
                address=w.address,
                do_not_call=False,
            )
        )
        repo.upsert_waiting_entry(
            WaitingListCreate(
                waiting_id=wait_id,
                customer_id=customer.customer_id,
                appliance_type=w.appliance.value,
                preferred_date=visit_date,
                preferred_time_slot=w.preferred_time_slot,
                priority=w.priority,
                status=WaitingListStatus.WAITING,
            )
        )

    return {
        "technicians": len(TECHNICIANS_SPEC),
        "booked_visits": len(BOOKED_VISITS_SPEC),
        "waiting_list": len(WAITING_LIST_SPEC),
        "customers": len(BOOKED_VISITS_SPEC) + len(WAITING_LIST_SPEC),
    }


def seed_mongo_data(mongo_repo: MongoRepository) -> int:
    """Idempotently seed initial extracted_details repair descriptions in MongoDB."""
    for v in BOOKED_VISITS_SPEC:
        visit_id = str(_det_uuid(v.key))
        mongo_repo.upsert_extracted_details(
            ExtractedDetailsDocument(
                visit_id=visit_id,
                appliance=v.appliance.value,
                problem_description=v.problem_description,
                landmark=v.landmark,
                preferred_time_slot=v.time_slot,
                urgency=v.urgency,
                missing_fields=[],
            )
        )
    return len(BOOKED_VISITS_SPEC)
