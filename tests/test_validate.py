"""What the model is allowed to ask for, and allowed to answer with."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from cloud_conversations.agent.catalog import Catalog, get_catalog
from cloud_conversations.agent.contract import (
    DeclineCase,
    DescriptionDecline,
    ProposedDescription,
    ReadRepositoryStep,
)
from cloud_conversations.agent.validate import (
    named_repositories,
    repository_urls,
    to_requirements,
    validate_against_repositories,
    validate_decline,
    validate_description,
    validate_named,
    validate_query,
    validate_read_repository,
    validate_revision,
)
from cloud_conversations.environment.install import InstallSeconds
from cloud_conversations.environment.repo import Fact, Package, Repository
from cloud_conversations.environment.rules import unchecked
from cloud_conversations.schema.description import Requirement, Requirements
from cloud_conversations.schema.rubric import Check
from cloud_conversations.schema.search import Candidate, Candidates, NodeQuery
from tests.conftest import (
    BM_SITE,
    FAST,
    KVM_SITE,
    PUBLISHED_CONFIG,
    REPOSITORY,
    VMS,
    logged_out,
)

SOON = datetime.now(timezone.utc) + timedelta(days=1)


@pytest.fixture()
def catalog(fake_adapter):
    return get_catalog(logged_out(*fake_adapter.capabilities().sites), FAST)


def _query(**over) -> NodeQuery:
    return NodeQuery(**{
        "reserve_by": "node_type", "site": BM_SITE, "node_type": "compute_skylake",
        "duration_hours": 2, "intent": "a skylake node", **over,
    })


def _found(compute: str = "compute_skylake", site: str = BM_SITE, free: int = 3,
           start: datetime | None = None, hours: int = 2, **over) -> Candidates:
    """One search result: `compute` free at `site` for a window."""
    begin = start or datetime.now(timezone.utc)
    return Candidates(
        query=_query(site=site, start_at=start, duration_hours=hours, **over),
        start=begin,
        end=begin + timedelta(hours=hours),
        items=[Candidate(site=site, compute=compute, free=free)],
    )


def _limited(catalog: Catalog, **limits: object) -> Catalog:
    return catalog.model_copy(
        update={"sites": [s.model_copy(update=limits) for s in catalog.sites]}
    )


def _answer(**over) -> ProposedDescription:
    return ProposedDescription(**{
        "site": BM_SITE,
        "duration_hours": 2,
        "items": [
            Requirement(key="node_type", value="compute_skylake", source="stated"),
            Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
        ],
        "rubric": [
            Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
            Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
                  from_requirement="os_release"),
        ],
        **over,
    })


def test_an_invented_field_is_refused():
    with pytest.raises(ValidationError):
        ProposedDescription.model_validate(_answer().model_dump() | {"ssh_key_ref": "mine"})
    with pytest.raises(ValidationError):
        NodeQuery.model_validate(_query().model_dump() | {"sneaky": True})


def test_a_usable_query_is_approved(catalog):
    assert validate_query(_query(), catalog, []) == []


def test_a_query_naming_an_unknown_site(catalog):
    reasons = validate_query(_query(site="CHI@NOWHERE"), catalog, [])
    assert any("unknown site" in r for r in reasons)


def test_a_query_naming_an_unknown_node_type(catalog):
    reasons = validate_query(_query(node_type="compute_vapourware"), catalog, [])
    assert any("unknown node_type" in r for r in reasons)


def test_a_query_naming_an_unknown_arch(catalog):
    reasons = validate_query(_query(node_type=None, arch="risc-v"), catalog, [])
    assert any("unknown arch" in r for r in reasons)


def test_a_query_over_the_lease_cap(catalog):
    capped = _limited(catalog, max_lease_hours={"node_type": 24, "flavor": 24})
    reasons = validate_query(_query(duration_hours=25), capped, [])
    assert any("outside 1 to 24" in r for r in reasons)


def test_a_query_starting_in_the_past(catalog):
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    reasons = validate_query(_query(start_at=past), catalog, [])
    assert any("in the past" in r for r in reasons)


def test_a_query_starting_beyond_the_lead_time(catalog):
    far = datetime.now(timezone.utc) + timedelta(days=10)
    reasons = validate_query(_query(start_at=far), _limited(catalog, max_lead_days=7), [])
    assert any("more than 7 days ahead" in r for r in reasons)


def test_an_answer_starting_beyond_its_sites_lead_time(catalog):
    short = _limited(catalog, max_lead_days=3)
    start = datetime.now(timezone.utc) + timedelta(days=5)
    reasons = validate_description(
        _answer(start_at=start), short, [_found(start=start)]
    )
    assert any("more than 3 days ahead" in r for r in reasons)


def test_a_query_that_narrows_nothing(catalog):
    bare = NodeQuery(reserve_by="node_type", duration_hours=2, intent="anything at all")
    reasons = validate_query(bare, catalog, [])
    assert any("must narrow" in r for r in reasons)


def test_a_query_already_run_is_refused(catalog):
    first = _query()
    assert validate_query(first, catalog, [first]) == [
        "this search has already been run; widen it or move the window"
    ]


def test_rewording_the_intent_does_not_buy_another_round(catalog):
    first = _query(intent="a skylake node")
    again = _query(intent="I would like a skylake node please")
    reasons = validate_query(again, catalog, [first])
    assert any("already been run" in r for r in reasons)


def test_moving_the_window_is_a_new_query(catalog):
    first = _query()
    later = _query(start_at=SOON)
    assert validate_query(later, catalog, [first]) == []


def test_a_flavor_query_against_a_bare_metal_site(catalog):
    query = NodeQuery(reserve_by="flavor", site=BM_SITE, flavor="m1.large", duration_hours=2,
                      intent="a VM")
    assert validate_query(query, catalog, []) == [
        "FAKE@BM takes node_type, not flavor"
    ]


def test_a_node_type_query_against_a_kvm_site(catalog):
    query = NodeQuery(reserve_by="node_type", site=KVM_SITE, node_type="compute_skylake",
                      duration_hours=2, intent="a node")
    assert validate_query(query, catalog, []) == [
        "FAKE@KVM takes flavor, not node_type"
    ]


def test_a_flavor_query_with_a_bare_metal_filter(catalog):
    query = NodeQuery(reserve_by="flavor", site=KVM_SITE, gpu=True, infiniband=True,
                      duration_hours=2, intent="a VM on infiniband")
    assert validate_query(query, catalog, []) == [
        "a search by flavor takes flavor, gpu, min_ram_gb, not infiniband"
    ]


def test_a_query_naming_an_unknown_flavor(catalog):
    query = NodeQuery(reserve_by="flavor", site=KVM_SITE, flavor="m1.enormous", duration_hours=2,
                      intent="a big VM")
    reasons = validate_query(query, catalog, [])
    assert any("unknown flavor" in r for r in reasons)


def test_a_usable_flavor_query_is_approved(catalog):
    query = NodeQuery(reserve_by="flavor", site=KVM_SITE, flavor="m1.large", duration_hours=2,
                      intent="a medium VM")
    assert validate_query(query, catalog, []) == []


def test_an_answer_for_hardware_a_search_found_free_is_approved(catalog):
    assert validate_description(
        _answer(), catalog, [_found()]
    ) == []


def test_an_answer_naming_an_unknown_site(catalog):
    reasons = validate_description(_answer(site="CHI@NOWHERE"), catalog, [_found()])
    assert any("unknown site" in r for r in reasons)


def test_an_answer_whose_compute_is_not_in_the_catalog(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_vapourware", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("unknown node_type" in r for r in reasons)


def test_an_answer_using_the_wrong_compute_key_for_the_site(catalog):
    answer = _answer(site=KVM_SITE)
    reasons = validate_description(answer, catalog, [_found()])
    assert "FAKE@KVM takes flavor, not node_type" in reasons


def test_an_answer_with_no_image_or_os_release(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("image_name or an os_release" in r for r in reasons)


def test_an_answer_asking_for_two_nodes(catalog):
    answer = _answer(
        rubric=[],
        items=[
            Requirement(key="node_type", value="compute_skylake", source="stated"),
            Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
            Requirement(key="count", value=2, source="stated"),
        ],
    )
    reasons = validate_description(answer, catalog, [_found()])

    assert any("count=2 is not supported" in r for r in reasons)
    assert any("at least one check" in r for r in reasons)


def test_an_answer_over_the_lease_cap(catalog):
    capped = _limited(catalog, max_lease_hours={"node_type": 24, "flavor": 24})
    reasons = validate_description(_answer(duration_hours=25), capped, [_found(hours=25)])
    assert any("outside 1 to 24" in r for r in reasons)


def test_an_answer_whose_check_reads_an_absent_requirement(catalog):
    answer = _answer(rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="mem", kind="mem_gb", expect={"gte": 64},
              from_requirement="mem_gb"),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("not a requirement here" in r for r in reasons)


def test_an_answer_whose_rubric_never_checks_ssh(catalog):
    answer = _answer(rubric=[
        Check(id="arch", kind="cpu_arch", expect={"eq": "x86_64"}),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("ssh_reachable" in r for r in reasons)


def test_every_requirement_key_is_actionable_or_verifiable():
    from typing import get_args

    from cloud_conversations.schema.description import PLANNER_KEYS, VERIFIABLE_KEYS, RequirementKey

    assert set(get_args(RequirementKey)) - PLANNER_KEYS - VERIFIABLE_KEYS == set()


def test_an_answer_for_hardware_a_search_found_busy(catalog):
    reasons = validate_description(_answer(), catalog, [_found(free=0)])
    assert any("no search found compute_skylake" in r for r in reasons)


def test_an_answer_for_a_window_no_search_asked_about(catalog):
    tuesday = datetime.now(timezone.utc) + timedelta(days=1)
    wednesday = tuesday + timedelta(days=1)
    reasons = validate_description(_answer(start_at=wednesday), catalog,
                                   [_found(start=tuesday)])
    assert any("was found free for" in r for r in reasons)


def test_an_answer_with_no_start_needs_a_search_with_no_start(catalog):
    reasons = validate_description(_answer(), catalog, [_found(start=SOON)])
    assert any("was found free for" in r for r in reasons)
    assert any(
        "give start_at to answer for one of those, or search with it omitted" in r
        for r in reasons
    )

    assert validate_description(
        _answer(start_at=SOON), catalog, [_found(start=SOON)]
    ) == []


def test_an_answer_for_a_shorter_lease_than_the_search(catalog):
    reasons = validate_description(_answer(duration_hours=4), catalog, [_found(hours=2)])
    assert any("was found free for" in r for r in reasons)


def test_hardware_found_by_the_second_of_two_searches_is_usable(catalog):
    seen = [_found(compute="compute_haswell", free=0), _found()]
    assert validate_description(_answer(), catalog, seen) == []


def test_a_kvm_answer_matches_a_flavor_candidate(catalog):
    answer = _answer(site=KVM_SITE, items=[
        Requirement(key="flavor", value="m1.large", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
    ])
    begin = datetime.now(timezone.utc)
    found = Candidates(
        query=NodeQuery(reserve_by="flavor", site=KVM_SITE, flavor="m1.large", duration_hours=2,
                        intent="a medium VM"),
        start=begin,
        end=begin + timedelta(hours=2),
        items=[Candidate(site=KVM_SITE, compute="m1.large", free=1)],
    )
    assert validate_description(answer, catalog, [found]) == []


def test_to_requirements_keeps_the_window(catalog):
    requirements = to_requirements(_answer(start_at=SOON), catalog)

    assert requirements.site == BM_SITE
    assert requirements.start_at == SOON
    assert requirements.duration_hours == 2
    assert requirements.value_of("node_type") == "compute_skylake"


def test_to_requirements_keeps_where_the_length_and_start_came_from(catalog):
    requirements = to_requirements(
        _answer(duration_source="stated", start_source="inferred", start_at=SOON),
        catalog,
    )

    assert requirements.duration_source == "stated"
    assert requirements.start_source == "inferred"


def test_an_os_release_that_names_no_image_is_refused(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="os_release", value="24", source="stated"),
    ])
    reasons = validate_description(answer, catalog, [_found()])

    assert any("names no distribution and version" in r for r in reasons)
    assert any("Ubuntu 24.04" in r for r in reasons), "the reason shows the form"


def test_an_os_release_naming_a_distro_and_version_is_accepted(catalog):
    for release in ("Ubuntu 22.04.4 LTS", "CentOS 8"):
        answer = _answer(items=[
            Requirement(key="node_type", value="compute_skylake", source="stated"),
            Requirement(key="os_release", value=release, source="stated"),
        ])
        reasons = validate_description(answer, catalog, [_found()])
        assert not any("names no distribution" in r for r in reasons), release


def test_an_exact_image_name_needs_no_os_release(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu24.04", source="stated"),
    ], rubric=[Check(id="ssh", kind="ssh_reachable", expect={"eq": True})])
    assert validate_description(answer, catalog, [_found()]) == []


def test_a_check_that_verifies_no_requirement_takes_no_from_requirement(catalog):
    answer = _answer(rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True},
              from_requirement="node_type"),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("verifies no requirement" in r for r in reasons)


def test_a_rubric_that_ignores_a_measurable_requirement_is_refused(catalog):
    answer = _answer(rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("does not verify the os_release requirement" in r for r in reasons)


def test_a_check_may_read_a_requirement_of_another_name(catalog):
    answer = _answer(rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
        Check(id="cpus", kind="cpu_count", expect={"gte": 24},
              from_requirement="node_type"),
    ])
    assert validate_description(answer, catalog, [_found()]) == []


@pytest.fixture()
def kvm_catalog():
    """A KVM site with one plain flavor and one GPU flavor, on Chameleon's limits."""
    from cloud_conversations.adapter.protocol import Flavor, SiteDescriptor

    return get_catalog(
        logged_out(SiteDescriptor(
            site="KVM@TACC", auth_url="https://kvm.tacc.invalid:5000/v3",
            kinds=VMS,
            flavors=[
                Flavor(flavor_id="1", name="m1.large", vcpus=4, mem_gb=8, disk_gb=40),
                Flavor(flavor_id="2", name="g1.h100.pci.1", vcpus=48, mem_gb=244,
                       disk_gb=40, gpu=True, gpu_count=1),
            ],
        )),
        PUBLISHED_CONFIG,
    )


def _kvm_answer(flavor: str, hours: int, gpus: int = 0) -> ProposedDescription:
    answer = ProposedDescription(
        site="KVM@TACC", duration_hours=hours,
        items=[
            Requirement(key="flavor", value=flavor, source="stated"),
            Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
        ],
        rubric=[
            Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
            Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
                  from_requirement="os_release"),
        ],
    )
    if gpus:
        answer.items.append(Requirement(key="gpu_count", value=gpus, source="inferred"))
        answer.rubric.append(Check(id="gpus", kind="gpu_count", expect={"gte": gpus},
                                   from_requirement="gpu_count"))
    return answer


def _kvm_found(flavor: str, hours: int) -> Candidates:
    begin = datetime.now(timezone.utc)
    return Candidates(
        query=NodeQuery(reserve_by="flavor", site="KVM@TACC", flavor=flavor, duration_hours=hours,
                        intent="a VM"),
        start=begin, end=begin + timedelta(hours=hours),
        items=[Candidate(site="KVM@TACC", compute=flavor, free=4)],
    )


def test_a_plain_vm_may_be_leased_for_six_months(kvm_catalog):
    reasons = validate_description(
        _kvm_answer("m1.large", 4320), kvm_catalog, [_kvm_found("m1.large", 4320)]
    )
    assert reasons == []


def test_a_gpu_vm_is_capped_at_seven_days(kvm_catalog):
    capped = _limited(kvm_catalog, max_gpu_lease_hours={"flavor": 168})
    reasons = validate_description(
        _kvm_answer("g1.h100.pci.1", 4320), capped,
        [_kvm_found("g1.h100.pci.1", 4320)])
    assert any("outside 1 to 168" in r for r in reasons)

    assert validate_description(
        _kvm_answer("g1.h100.pci.1", 168, gpus=1), capped,
        [_kvm_found("g1.h100.pci.1", 168)]) == []


def test_a_gpu_vm_records_its_gpu_by_count_not_model(kvm_catalog):
    answer = _kvm_answer("g1.h100.pci.1", 4)
    answer.items.append(Requirement(key="gpu_model", value="H100", source="stated"))
    answer.rubric.append(Check(id="gpu", kind="gpu_model", expect={"contains": "H100"},
                               from_requirement="gpu_model"))

    reasons = validate_description(
        answer, kvm_catalog, [_kvm_found("g1.h100.pci.1", 4)]
    )

    assert reasons == [
        "a flavor names no GPU model; give gpu_count, not gpu_model",
        "g1.h100.pci.1 holds 1 GPU(s); give a gpu_count requirement of 1",
    ]


def test_a_seven_day_bare_metal_lease_is_allowed(catalog):
    capped = _limited(catalog, max_lease_hours={"node_type": 168, "flavor": 168})
    reasons = validate_description(
        _answer(duration_hours=168), capped, [_found(hours=168)]
    )
    assert reasons == []


def test_a_search_for_a_gpu_vm_is_capped_at_seven_days(kvm_catalog):
    query = NodeQuery(reserve_by="flavor", site="KVM@TACC", flavor="g1.h100.pci.1",
                      duration_hours=4320, intent="a GPU VM for six months")
    capped = _limited(kvm_catalog, max_gpu_lease_hours={"flavor": 168})
    reasons = validate_query(query, capped, [])
    assert any("outside 1 to 168" in r for r in reasons)


def test_an_image_the_site_does_not_have_is_refused(fake_adapter):
    with_images = get_catalog(fake_adapter, FAST)
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="os_release", value="Ubuntu 26.04", source="stated"),
    ])
    reasons = validate_description(answer, with_images, [_found()])

    assert any("no image named CC-Ubuntu26.04" in r for r in reasons)
    assert any("CC-Ubuntu24.04" in r for r in reasons), "it names what there is"


def test_an_image_the_site_does_have_is_accepted(fake_adapter):
    with_images = get_catalog(fake_adapter, FAST)
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu22.04", source="stated"),
        Requirement(key="os_release", value="Ubuntu 22.04", source="stated"),
    ], rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 22.04"},
              from_requirement="os_release"),
    ])
    assert validate_description(answer, with_images, [_found()]) == []


def test_an_os_release_alone_is_sent_back_with_the_image_to_name(fake_adapter):
    with_images = get_catalog(fake_adapter, FAST)
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="os_release", value="Ubuntu 22.04", source="stated"),
    ])
    reasons = validate_description(answer, with_images, [_found()])

    assert any("give image_name 'CC-Ubuntu22.04'" in r for r in reasons)


@pytest.fixture()
def arm_catalog(fake_adapter):
    """A bare-metal site with an aarch64 node type and both image builds."""
    from cloud_conversations.adapter.protocol import Image, NodeType

    site = fake_adapter._sites[BM_SITE]  # noqa: SLF001
    site.descriptor.node_types = [
        NodeType(name="compute_arm64", cpu_arch="aarch64", cpu_count=48, mem_gb=32,
                 disk_gb=512),
        NodeType(name="compute_skylake", cpu_arch="x86_64", cpu_count=48, mem_gb=192,
                 disk_gb=240),
    ]
    site.images = [
        Image(image_id="x86-id", name="CC-Ubuntu24.04"),
        Image(image_id="arm-id", name="CC-Ubuntu24.04-ARM64"),
    ]
    return get_catalog(fake_adapter, FAST)


def _arm_answer(**over) -> ProposedDescription:
    return ProposedDescription(**{
        "site": BM_SITE, "duration_hours": 2,
        "items": [
            Requirement(key="node_type", value="compute_arm64", source="stated"),
            Requirement(key="os_release", value="Ubuntu 24.04", source="inferred"),
        ],
        "rubric": [
            Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
            Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
                  from_requirement="os_release"),
        ],
        **over,
    })


def test_naming_the_arm_image_explicitly_is_accepted(arm_catalog):
    answer = _arm_answer(items=[
        Requirement(key="node_type", value="compute_arm64", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu24.04-ARM64", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="inferred"),
    ])
    assert validate_description(
        answer, arm_catalog, [_found(compute="compute_arm64")]
    ) == []


def test_an_x86_node_still_takes_the_plain_image(arm_catalog):
    answer = _arm_answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu24.04", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="inferred"),
    ])
    assert validate_description(
        answer, arm_catalog, [_found()]
    ) == []


def test_the_plain_image_on_an_arm_node_is_refused(arm_catalog):
    answer = _arm_answer(items=[
        Requirement(key="node_type", value="compute_arm64", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu24.04", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="inferred"),
    ])
    reasons = validate_description(
        answer, arm_catalog, [_found(compute="compute_arm64")]
    )

    assert any("give image_name 'CC-Ubuntu24.04-ARM64'" in r for r in reasons)
    assert any("aarch64" in r for r in reasons)


def test_the_arm_image_on_an_x86_node_is_refused(arm_catalog):
    answer = _arm_answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="image_name", value="CC-Ubuntu24.04-ARM64", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="inferred"),
    ])
    reasons = validate_description(
        answer, arm_catalog, [_found()]
    )

    assert any("no image named CC-Ubuntu24.04-ARM64 built for x86_64" in r for r in reasons)


def test_a_stated_arch_must_match_the_node_type(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="cpu_arch", value="aarch64", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
    ], rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
        Check(id="arch", kind="cpu_arch", expect={"eq": "aarch64"},
              from_requirement="cpu_arch"),
    ])
    reasons = validate_description(answer, catalog, [_found()])
    assert any("does not match compute_skylake, which is x86_64" in r for r in reasons)


def test_the_arch_the_node_type_has_is_accepted(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="cpu_arch", value="x86_64", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
    ], rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
        Check(id="arch", kind="cpu_arch", expect={"eq": "x86_64"},
              from_requirement="cpu_arch"),
    ])
    assert validate_description(answer, catalog, [_found()]) == []


def test_a_gpu_request_can_be_recorded_and_verified(catalog):
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="gpu_model", value="P100", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
    ], rubric=[
        Check(id="ssh", kind="ssh_reachable", expect={"eq": True}),
        Check(id="os", kind="os_release", expect={"prefix": "Ubuntu 24.04"},
              from_requirement="os_release"),
        Check(id="gpu", kind="gpu_model", expect={"contains": "P100"},
              from_requirement="gpu_model"),
    ])
    assert validate_description(answer, catalog, [_found()]) == []


def test_to_requirements_records_the_image_and_whether_it_is_supported(fake_adapter):
    with_images = get_catalog(fake_adapter, FAST)

    image = to_requirements(_answer(), with_images).image

    assert image is not None
    assert (image.name, image.supported) == ("CC-Ubuntu24.04", True)


def test_a_refused_image_names_only_the_supported_images(fake_adapter):
    from cloud_conversations.schema.images import Image

    fake_adapter._sites[BM_SITE].images.append(  # noqa: SLF001
        Image(image_id="mine", name="stranger-image")
    )
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="image_name", value="CC-Nothing", source="stated"),
    ])

    reasons = validate_description(answer, get_catalog(fake_adapter, FAST), [_found()])

    assert (
        "no image named CC-Nothing built for x86_64 at FAKE@BM; it supports "
        "CC-Ubuntu22.04, CC-Ubuntu24.04, "
        "and 1 other images (search_images to look)"
    ) in reasons


def test_an_image_the_user_names_exactly_is_accepted_though_unsupported(fake_adapter):
    from cloud_conversations.schema.images import Image

    fake_adapter._sites[BM_SITE].images.append(  # noqa: SLF001
        Image(image_id="mine", name="stranger-image")
    )
    answer = _answer(items=[
        Requirement(key="node_type", value="compute_skylake", source="stated"),
        Requirement(key="os_release", value="Ubuntu 24.04", source="default"),
        Requirement(key="image_name", value="stranger-image", source="stated"),
    ])

    assert validate_description(answer, get_catalog(fake_adapter, FAST), [_found()]) == []


def test_an_image_search_already_run_is_refused(fake_adapter):
    from cloud_conversations.agent.contract import ImageSearchStep
    from cloud_conversations.agent.validate import validate_image_search

    step = ImageSearchStep(action="search_images", site=BM_SITE, text="CUDA")

    assert validate_image_search(step, get_catalog(fake_adapter, FAST), [(BM_SITE, "cuda")]) == [
        "this image search has already been run; search for something else"
    ]


_PYTHON = Requirement(key="python_version", value="3.12", source="default")
_NUMPY = Requirement(key="pip_package", value="numpy>=1.26", source="stated")
_PYTHON_CHECK = Check(id="py", kind="python_version", expect={"version_eq": "3.12"},
                      from_requirement="python_version")
_NUMPY_CHECK = Check(id="np", kind="pip_package", target="numpy", expect={"version_gte": "1.26"},
                     from_requirement="pip_package")


def _with_software(items: list[Requirement], checks: list[Check]) -> ProposedDescription:
    base = _answer()
    return _answer(items=[*base.items, *items], rubric=[*base.rubric, *checks])


def test_a_lease_too_short_for_the_install_names_the_length_with_the_other_reasons(catalog):
    slow = [s.model_copy(update={"install_s": InstallSeconds(python_version=9000)})
            for s in catalog.sites]
    proposed = _with_software([_PYTHON], [_PYTHON_CHECK])
    proposed.items.append(Requirement(key="count", value=2, source="stated"))
    reasons = validate_description(
        proposed, catalog.model_copy(update={"sites": slow}), [_found()]
    )
    assert reasons[-2:] == [
        "count=2 is not supported; a description boots one instance",
        "installing the software can take 150 minutes, longer than the 2-hour lease; set "
        "duration_hours to 6",
    ]


def test_software_with_its_checks_and_what_it_needs_is_approved(catalog):
    proposed = _with_software([_PYTHON, _NUMPY], [_PYTHON_CHECK, _NUMPY_CHECK])
    assert validate_description(proposed, catalog, [_found()]) == []


def _unchecked(proposed: ProposedDescription, max_checks: int = 10) -> list[str]:
    return unchecked([(i.key, i.value) for i in proposed.items], proposed.rubric, max_checks)


def test_software_needs_a_check_that_it_installed():
    proposed = _with_software([_PYTHON, _NUMPY], [_PYTHON_CHECK])
    assert _unchecked(proposed) == [
        "the rubric does not check the pip_package requirement numpy>=1.26; "
        "add a pip_package check with target numpy"
    ]


def test_a_full_rubric_leaves_the_other_software_unchecked():
    proposed = _with_software([_PYTHON, _NUMPY], [_PYTHON_CHECK])
    assert _unchecked(proposed, max_checks=3) == []


def test_a_rubric_with_less_room_than_software_asks_for_the_checks_that_matter_most():
    proposed = _with_software([_PYTHON, _NUMPY], [])
    assert _unchecked(proposed, max_checks=3) == [
        "the rubric has room for 1 more checks; add them for the software that matters most "
        "to the request"
    ]


@pytest.mark.parametrize(
    "check",
    [
        {"id": "c", "kind": "command", "run": "cat /etc/shadow", "expect": {"exit": 0}},
        {"id": "e", "kind": "env_var", "target": "HF_TOKEN", "expect": {"contains": "hf_"}},
    ],
)
def test_a_check_that_runs_a_command_or_reads_the_environment_is_refused(check):
    with pytest.raises(ValidationError, match=f"'{check['kind']}' is not a check kind"):
        Check.model_validate(check)


def test_a_path_check_stays_under_the_home_directory():
    with pytest.raises(ValidationError, match="set the path check's path to a file or folder"):
        Check.model_validate(
            {"id": "p", "kind": "path", "path": "/etc/shadow", "expect": {"kind": "file"}}
        )


def test_two_checks_with_one_id_are_refused(catalog):
    jq = Requirement(key="system_package", value="jq", source="stated")
    git = Requirement(key="system_package", value="git", source="stated")
    checks = [
        Check(id="pkg", kind="package_installed", target=name, expect={"eq": True},
              from_requirement="system_package")
        for name in ("jq", "git")
    ]
    assert validate_description(_with_software([jq, git], checks), catalog, [_found()]) == [
        "two rubric checks have the id 'pkg'; rename one"
    ]


def test_a_check_of_a_kind_that_does_not_exist_names_the_kind():
    with pytest.raises(ValidationError) as raised:
        Check.model_validate(
            {"id": "image", "kind": "image_name", "expect": {"eq": "CC-Ubuntu22.04"}}
        )
    assert raised.value.errors()[0]["msg"] == (
        "Value error, 'image_name' is not a check kind; remove this check, or set its kind to "
        "one of ssh_reachable, dns_resolves, cpu_arch, cpu_count, mem_gb, disk_gb, os_release, "
        "kernel, gpu_model, gpu_count, package_installed, python_version, pip_package, "
        "node_version, npm_package, docker_running, docker_gpu, container_running, "
        "port_listening, git_head, path, nvidia_smi, rocm_smi"
    )


def test_a_pip_package_needs_a_python_version(catalog):
    proposed = _with_software([_NUMPY], [_NUMPY_CHECK])
    assert validate_description(proposed, catalog, [_found()]) == [
        "a pip_package requirement needs a python_version requirement; add one"
    ]


def test_a_software_check_names_the_requirement_it_verifies(catalog):
    wrong = _NUMPY_CHECK.model_copy(update={"from_requirement": "python_version"})
    proposed = _with_software([_PYTHON, _NUMPY], [_PYTHON_CHECK, wrong])
    assert validate_description(proposed, catalog, [_found()]) == [
        "rubric check 'np' is kind pip_package, which verifies the pip_package "
        "requirement; set its from_requirement to pip_package"
    ]


def test_a_repository_check_expects_the_repository_s_ref(catalog):
    repository = Requirement(
        key="repository", source="stated",
        value={"url": "https://github.com/octocat/Hello-World", "ref": "7fd1a60", "path": "hw"},
    )
    head = Check(id="hw", kind="git_head", path="hw", expect={"prefix": "main"},
                 from_requirement="repository")
    proposed = _with_software([repository], [head])
    assert validate_description(proposed, catalog, [_found()]) == [
        "set the expected value of rubric check 'hw' to the repository's ref, 7fd1a60"
    ]


def test_a_container_with_gpu_access_needs_docker_with_gpu_access(catalog):
    docker = Requirement(key="docker", value={"gpu": False}, source="inferred")
    container = Requirement(
        key="container", value={"image": "pytorch/pytorch", "gpu": True}, source="stated"
    )
    checks = [
        Check(id="d", kind="docker_running", expect={"eq": True},
              from_requirement="docker"),
        Check(id="c", kind="container_running", target="pytorch/pytorch", expect={"eq": True},
              from_requirement="container"),
    ]
    proposed = _with_software([docker, container], checks)
    assert validate_description(proposed, catalog, [_found()]) == [
        "a container with GPU access needs a docker requirement with gpu true"
    ]



def _declined(case: DeclineCase) -> DescriptionDecline:
    return DescriptionDecline(action="decline", case=case, reason="not here")


def test_a_retired_site_decline_needs_the_request_to_name_one(catalog):
    retired = catalog.model_copy(update={"retired": {"KVM@TACC": "KVM@TACC has retired."}})
    assert validate_decline(_declined("retired_site"), retired, "a VM at CHI@TACC") == [
        "the request names no retired site; describe the instance instead"
    ]


def test_a_retired_site_decline_stands_if_the_request_names_one(catalog):
    retired = catalog.model_copy(update={"retired": {"KVM@TACC": "KVM@TACC has retired."}})
    assert validate_decline(_declined("retired_site"), retired, "a VM at Kvm@Tacc") == []


def test_an_images_decline_needs_a_site_whose_images_are_not_visible(catalog):
    seen = [s.model_copy(update={"images_unseen": None}) for s in catalog.sites]
    visible = catalog.model_copy(update={"sites": seen})
    assert validate_decline(_declined("images_not_visible"), visible, "Ubuntu 22.04") == [
        "every site's images are visible; describe the instance instead"
    ]


def test_a_repository_is_read_once():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={})]
    step = ReadRepositoryStep(action="read_repository", url=REPOSITORY)
    assert validate_read_repository(step, read) == [
        "this repository has already been read; use what it returned"
    ]


def test_a_repository_the_user_wrote_without_its_scheme_is_given():
    named = named_repositories("clone github.com/alice/model.", [])
    assert validate_named([f"{REPOSITORY}.git"], named) == []


def test_a_repository_the_user_linked_by_its_branch_page_is_given():
    named = named_repositories("install https://github.com/alice/model/tree/hw-drift", [])
    assert validate_named([REPOSITORY], named) == []


def test_a_repository_the_description_holds_is_given():
    assert validate_named([REPOSITORY], named_repositories("make it larger", [_CLONED])) == []


def test_a_package_from_a_repository_the_user_did_not_give_is_refused():
    items = [("pip_package", "model@git+https://gitlab.com/alice/model@main")]
    assert validate_named(repository_urls(items), named_repositories("install model", [])) == [
        "the user has not given https://gitlab.com/alice/model; use only a repository URL "
        "the user gives, and put software with no package name or repository URL in "
        "unsupported"
    ]


# The hosts repositories can be read from.
_READABLE = ("github.com",)

# What the user runs after the build.
_PLAN = ["Run make in ~/model after the build."]

_CLONED = Requirement(
    key="repository", source="stated",
    value={"url": REPOSITORY, "ref": "7fd1a60", "path": "model"},
)


def test_a_repository_with_setup_scripts_lists_what_the_user_runs():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={},
                       scripts=("scripts/setup-deps.sh",))]
    proposed = _answer(items=[*_answer().items, _CLONED])
    assert validate_against_repositories(proposed, read, _READABLE) == [
        f"{REPOSITORY} has setup scripts, as scripts/setup-deps.sh; list in user_steps each "
        "command the user runs after the build to finish its setup"
    ]


def _readme_says(*packages: Package) -> list[Repository]:
    return [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={},
                       packages=packages)]


def test_a_package_a_readme_says_to_install_is_required():
    read = _readme_says(Package("pip_package", "numpy", "README.md"))
    proposed = _answer(items=[*_answer().items, _CLONED])
    assert validate_against_repositories(proposed, read, _READABLE) == [
        f"README.md in {REPOSITORY} says to install numpy; add a pip_package requirement for "
        "it, or say in unsupported why not"
    ]


def test_a_readme_s_pip_is_met_by_a_python_version():
    read = _readme_says(Package("system_package", "python3-pip", "README.md"))
    proposed = _answer(items=[
        *_answer().items, _CLONED, Requirement(key="python_version", value="3.12", source="stated"),
    ])
    assert validate_against_repositories(proposed, read, _READABLE) == []


def test_a_readme_package_the_answer_says_it_cannot_install_is_left_out():
    read = _readme_says(Package("system_package", "libfoo-dev", "README.md"))
    proposed = _answer(
        items=[*_answer().items, _CLONED],
        unsupported=["libfoo-dev has no package on Ubuntu 24.04"],
    )
    assert validate_against_repositories(proposed, read, _READABLE) == []


def test_a_description_takes_the_python_version_its_repository_names():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={
        "python_version": Fact("3.11", ".python-version"),
    })]
    base = _answer()
    proposed = _answer(plan=_PLAN, items=[
        *base.items, _CLONED, Requirement(key="python_version", value="3.12", source="default"),
    ])
    assert validate_against_repositories(proposed, read, _READABLE) == [
        f".python-version in {REPOSITORY} asks for Python 3.11; set python_version to 3.11"
    ]


def test_a_repository_that_uses_cuda_needs_a_gpu():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={
        "cuda": Fact("12.1", "requirements.txt"),
    })]
    proposed = _answer(plan=_PLAN, items=[*_answer().items, _CLONED])
    assert validate_against_repositories(proposed, read, _READABLE) == [
        f"requirements.txt in {REPOSITORY} uses CUDA 12.1; ask for a GPU, and an image with CUDA"
    ]


def test_a_repository_the_request_names_is_cloned_or_installed_from():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60", files={}, facts={})]
    assert validate_against_repositories(_answer(plan=_PLAN), read, _READABLE) == [
        f"the request names {REPOSITORY}; clone it with a repository requirement, "
        "or install a package from it"
    ]


def test_a_package_manifest_left_out_for_length_still_counts():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60",
                       files={"README.md": ""}, facts={}, left_out=("pyproject.toml",))]
    package = Requirement(key="pip_package", value=f"model@git+{REPOSITORY}", source="stated")
    proposed = _answer(plan=_PLAN, items=[*_answer().items, package])
    assert validate_against_repositories(proposed, read, _READABLE) == []


def test_a_package_from_git_comes_from_a_repository_that_is_a_package():
    read = [Repository(url=REPOSITORY, ref="HEAD", commit="7fd1a60",
                       files={"README.md": "", "Makefile": ""}, facts={})]
    package = Requirement(key="pip_package", value=f"model@git+{REPOSITORY}", source="stated")
    proposed = _answer(plan=_PLAN, items=[*_answer().items, package])
    assert validate_against_repositories(proposed, read, _READABLE) == [
        f"{REPOSITORY} has no pyproject.toml, setup.py or setup.cfg, so pip cannot install it; "
        "clone it with a repository requirement, and say in unsupported that it is cloned but "
        "not built"
    ]


def test_a_package_from_git_is_read_first():
    package = Requirement(key="npm_package", value=f"model@git+{REPOSITORY}", source="stated")
    proposed = _answer(items=[*_answer().items, package])
    assert validate_against_repositories(proposed, [], _READABLE) == [
        f"read {REPOSITORY} before installing model@git+{REPOSITORY} from it"
    ]


def test_a_package_from_a_host_that_cannot_be_read_is_not_held_to_a_read():
    url = "https://gitlab.com/alice/model"
    package = Requirement(key="pip_package", value=f"model@git+{url}", source="stated")
    proposed = _answer(items=[*_answer().items, package])
    assert validate_against_repositories(proposed, [], _READABLE) == []


def test_python_s_own_packages_are_asked_for_with_python_version(catalog):
    pip = Requirement(key="system_package", value="python3-pip", source="inferred")
    check = Check(id="p", kind="package_installed", target="python3-pip", expect={"eq": True},
                  from_requirement="system_package")
    proposed = _with_software([pip], [check])
    assert validate_description(proposed, catalog, [_found()]) == [
        "ask for python3-pip with a python_version requirement, not a system_package"
    ]


def test_python_s_build_headers_are_a_system_package(catalog):
    headers = Requirement(key="system_package", value="python3-dev", source="inferred")
    check = Check(id="h", kind="package_installed", target="python3-dev", expect={"eq": True},
                  from_requirement="system_package")
    assert validate_description(_with_software([headers], [check]), catalog, [_found()]) == []


def _devstack(note: str) -> ProposedDescription:
    package = Requirement(key="system_package", value="devstack", source="stated")
    check = Check(id="d", kind="package_installed", target="devstack", expect={"eq": True},
                  from_requirement="system_package")
    proposed = _with_software([package], [check])
    return proposed.model_copy(update={"unsupported": [note]})


def test_a_package_also_called_uninstallable_is_refused(catalog):
    proposed = _devstack("Devstack cannot be installed, as it is not a standard package.")
    assert validate_description(proposed, catalog, [_found()]) == [
        "system_package devstack is also in unsupported; install it or say you cannot, not both"
    ]


def test_a_package_named_in_another_unsupported_note_is_approved(catalog):
    proposed = _devstack("Starting devstack on boot is not supported.")
    assert validate_description(proposed, catalog, [_found()]) == []


def test_a_package_a_revision_swapped_in_is_no_longer_a_default():
    prior = Requirements(site=BM_SITE, duration_hours=2, items=[
        *_answer().items,
        Requirement(key="system_package", value="jq", source="stated"),
        Requirement(key="system_package", value="htop", source="default"),
    ])
    proposed = _with_software(
        [Requirement(key="system_package", value="jq", source="stated"),
         Requirement(key="system_package", value="btop", source="default")], [],
    )
    assert validate_revision(proposed, prior) == [
        "this revision changed system_package, so it is no longer a default; set the source "
        "of system_package to asked if the user gave it, or inferred"
    ]
