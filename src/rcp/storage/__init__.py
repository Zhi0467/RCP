"""Every RCP operational record, stored in one SQLite file.

`AppStore` is the whole public surface. Its behaviour is split across topic
mixins purely so no single module carries ten thousand lines; the split is an
implementation detail and nothing outside this package should import a mixin.
Record models and exceptions live in `models` and are re-exported here.
"""

from __future__ import annotations

from rcp.storage.agent_schedules import AgentSchedulesStoreMixin
from rcp.storage.agent_tasks import AgentTaskStoreMixin
from rcp.storage.agent_threads import AgentThreadStoreMixin
from rcp.storage.agents import AgentStoreMixin
from rcp.storage.approval_cards import ApprovalCardStoreMixin
from rcp.storage.artifact_imports import ArtifactImportStoreMixin
from rcp.storage.artifact_models import (
    Artifact,
    ArtifactFile,
    ArtifactVersion,
    ArtifactVersionConflict,
)
from rcp.storage.artifacts import ArtifactStoreMixin
from rcp.storage.auto_research import AutoResearchStoreMixin
from rcp.storage.auto_research_children import AutoResearchChildrenStoreMixin
from rcp.storage.base import AppStoreBase
from rcp.storage.branch_names import BranchNameStoreMixin
from rcp.storage.bulletin import BulletinStoreMixin
from rcp.storage.chat_display import ChatDisplayStoreMixin
from rcp.storage.chat_forks import ChatForkStoreMixin
from rcp.storage.client_requests import ClientRequestStoreMixin
from rcp.storage.comments import CommentStoreMixin
from rcp.storage.compute_jobs import ComputeJobStoreMixin
from rcp.storage.consolidation import ConsolidationStoreMixin
from rcp.storage.conversation_worktrees import ConversationWorktreeStoreMixin
from rcp.storage.digest import DigestStoreMixin
from rcp.storage.episodes import EpisodeStoreMixin
from rcp.storage.evidence_flags import EvidenceFlagStoreMixin
from rcp.storage.experiments import ExperimentStoreMixin
from rcp.storage.models import *  # noqa: F401,F403
from rcp.storage.models import __all__ as _model_names
from rcp.storage.notifications import NotificationStoreMixin
from rcp.storage.owner_auth import OwnerAuthStoreMixin
from rcp.storage.paper_git_links import PaperGitLinkStoreMixin
from rcp.storage.project_groups import ProjectGroupStoreMixin
from rcp.storage.projects import ProjectStoreMixin
from rcp.storage.proposal_parks import ProposalParkStoreMixin
from rcp.storage.proposal_refresh_baselines import ProposalRefreshBaselineStoreMixin
from rcp.storage.provider_logins import ProviderLoginStoreMixin
from rcp.storage.provider_session_sweeps import ProviderSessionSweepStoreMixin
from rcp.storage.provisioning import ProjectProvisioningStoreMixin
from rcp.storage.question_models import (
    QuestionArgumentConflict,
    QuestionOrigin,
    QuestionRecord,
    QuestionStateConflict,
)
from rcp.storage.questions import QuestionStoreMixin
from rcp.storage.research_views import ResearchViewStoreMixin
from rcp.storage.restore_detachment import RestoreDetachmentStoreMixin
from rcp.storage.rows import RowMappingMixin
from rcp.storage.share_links import ShareLinkStoreMixin
from rcp.storage.space_machines import SpaceMachineStoreMixin
from rcp.storage.spaces import SpaceStoreMixin
from rcp.storage.transfer import ProjectTransferStoreMixin
from rcp.storage.watchers import WatcherStoreMixin


class AppStore(
    AgentStoreMixin,
    AgentThreadStoreMixin,
    AgentSchedulesStoreMixin,
    ApprovalCardStoreMixin,
    ProposalParkStoreMixin,
    ProposalRefreshBaselineStoreMixin,
    PaperGitLinkStoreMixin,
    ProviderSessionSweepStoreMixin,
    ResearchViewStoreMixin,
    BranchNameStoreMixin,
    ClientRequestStoreMixin,
    OwnerAuthStoreMixin,
    DigestStoreMixin,
    ConsolidationStoreMixin,
    BulletinStoreMixin,
    CommentStoreMixin,
    ShareLinkStoreMixin,
    EvidenceFlagStoreMixin,
    QuestionStoreMixin,
    NotificationStoreMixin,
    SpaceMachineStoreMixin,
    ProviderLoginStoreMixin,
    ComputeJobStoreMixin,
    ChatDisplayStoreMixin,
    ChatForkStoreMixin,
    ConversationWorktreeStoreMixin,
    ProjectTransferStoreMixin,
    RestoreDetachmentStoreMixin,
    SpaceStoreMixin,
    ProjectProvisioningStoreMixin,
    ProjectGroupStoreMixin,
    ProjectStoreMixin,
    ArtifactStoreMixin,
    ArtifactImportStoreMixin,
    EpisodeStoreMixin,
    AutoResearchStoreMixin,
    AutoResearchChildrenStoreMixin,
    ExperimentStoreMixin,
    WatcherStoreMixin,
    AgentTaskStoreMixin,
    RowMappingMixin,
    AppStoreBase,
):
    """One SQLite file holding every operational record RCP keeps.

    The mixins do not override each other, so the inheritance order carries no
    precedence meaning; it only groups the methods by topic.
    """


__all__ = [
    *_model_names,
    "AppStore",
    "QuestionArgumentConflict",
    "QuestionOrigin",
    "QuestionRecord",
    "QuestionStateConflict",
    "Artifact",
    "ArtifactFile",
    "ArtifactVersion",
    "ArtifactVersionConflict",
]
