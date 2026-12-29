"""The route literal is the structural safety net for route extraction; it records the
route surface, not ownership, so it stays unchanged when a handler moves.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from .helpers import create_named_app

RouteEntry = tuple[tuple[str, ...], str]


_FROZEN_ROUTE_INVENTORY: tuple[RouteEntry, ...] = (
    (("GET", "HEAD"), "/openapi.json"),
    (("GET", "HEAD"), "/docs"),
    (("GET", "HEAD"), "/docs/oauth2-redirect"),
    (("GET", "HEAD"), "/redoc"),
    (("GET",), "/api/health"),
    (("GET",), "/api/health/details"),
    (("POST",), "/api/owner/exchange"),
    (("POST",), "/api/owner/redeem"),
    (("POST",), "/api/owner/logout"),
    (("GET",), "/api/owner/sessions"),
    (("DELETE",), "/api/owner/sessions/{session_id}"),
    (("GET",), "/api/update-notice"),
    (("POST",), "/api/client-events"),
    (("GET",), "/api/server-status"),
    (("GET",), "/api/identity"),
    (("PATCH",), "/api/identity"),
    (("POST",), "/api/team/enroll"),
    (("POST",), "/api/team/session/exchange"),
    (("POST",), "/api/team/session/logout"),
    (("GET",), "/api/team/sessions"),
    (("POST",), "/api/team/sessions/{session_id}/revoke"),
    (("POST",), "/api/team/devices/pairings"),
    (("GET",), "/api/team/devices/pairings/{pairing_id}"),
    (("POST",), "/api/team/devices/pair"),
    (("GET",), "/api/team/invitations"),
    (("POST",), "/api/team/invitations"),
    (("POST",), "/api/team/invitations/{invitation_id}/revoke"),
    (("POST",), "/api/team/credential/rotate"),
    (("POST",), "/api/team/credential/revoke"),
    (("GET",), "/api/team/space"),
    (("PATCH",), "/api/team/space"),
    (("GET",), "/api/team/phone-access"),
    (("POST",), "/api/team/phone-access/start"),
    (("PUT",), "/api/team/phone-access/token"),
    (("POST",), "/api/team/phone-access/invites"),
    (("GET",), "/api/projects"),
    (("POST",), "/api/resource-watermarks"),
    (("GET",), "/api/episodes"),
    (("GET",), "/api/space/runs"),
    (("GET",), "/api/space/users"),
    (("GET",), "/api/space/machines"),
    (("POST",), "/api/space/machines"),
    (("POST",), "/api/space/machines/host-key"),
    (("PATCH",), "/api/space/machines/{machine_id}"),
    (("GET",), "/api/space/machines/{machine_id}/browser"),
    (("GET",), "/api/space/machines/{machine_id}/dependencies"),
    (("POST",), "/api/space/machines/{machine_id}/browser/install"),
    (("POST",), "/api/space/machines/{machine_id}/linger"),
    (("DELETE",), "/api/space/machines/{machine_id}"),
    (("POST",), "/api/space/machines/{machine_id}/compute/check"),
    (("POST",), "/api/space/machines/{machine_id}/providers/{provider}/resolve"),
    (("POST",), "/api/space/machines/{machine_id}/directories"),
    (("GET",), "/api/project-invitations"),
    (("POST",), "/api/project-invitations/{invitation_id}/{response}"),
    (("GET",), "/api/providers"),
    (("GET",), "/api/providers/logins"),
    (("POST",), "/api/space/machines/{machine_id}/providers/{provider}/update"),
    (("GET",), "/api/providers/logins/settings"),
    (("PUT",), "/api/providers/{provider}/logins/setting"),
    (("POST",), "/api/providers/{provider}/logins/add"),
    (("POST",), "/api/providers/{provider}/logins/remove"),
    (("POST",), "/api/providers/{provider}/logins/verify"),
    (("POST",), "/api/providers/{provider}/logins/sign-in"),
    (("GET",), "/api/providers/{provider}/logins/sign-in/{attempt_id}"),
    (("POST",), "/api/providers/{provider}/logins/sign-in/{attempt_id}/cancel"),
    (("POST",), "/api/providers/{provider}/logins/sign-in/{attempt_id}/code"),
    (("POST",), "/api/providers/{provider}/logins/token"),
    (("POST",), "/api/providers/{provider}/logins/sign-out"),
    (("GET",), "/api/service-connections"),
    (("POST",), "/api/service-connections"),
    (("POST",), "/api/service-connections/models"),
    (("GET",), "/api/service-connections/{connection_id}/models"),
    (("DELETE",), "/api/service-connections/{connection_id}"),
    (("PUT",), "/api/service-connections/selection"),
    (("PUT",), "/api/service-connections/{connection_id}"),
    (("POST",), "/api/service-connections/{connection_id}/transcribe"),
    (("GET",), "/api/voice/settings"),
    (("PUT",), "/api/voice/settings"),
    (("POST",), "/api/voice/sessions"),
    (("GET",), "/api/agent-threads"),
    (("GET",), "/api/agent-threads/cards"),
    (("GET",), "/api/agent-threads/running"),
    (("GET",), "/api/agent-threads/{thread_id}/references"),
    (("GET",), "/api/agent-threads/{thread_id}/transcript"),
    (("POST",), "/api/agent-threads/{thread_id}/title"),
    (("POST",), "/api/agent-threads/{thread_id}/agent"),
    (("POST",), "/api/agent-threads/{thread_id}/read"),
    (("GET",), "/api/agent-threads/{thread_id}/browser"),
    (("POST",), "/api/agent-threads/{thread_id}/archive"),
    (("POST",), "/api/agent-threads/{thread_id}/branch"),
    (("PUT",), "/api/agent-threads/{thread_id}/browser"),
    (("POST",), "/api/agent-threads/{thread_id}/turns"),
    (("POST",), "/api/agent-threads/{thread_id}/attachments"),
    (("DELETE",), "/api/agent-threads/{thread_id}/attachments/{attachment_id}"),
    (("GET",), "/api/agent-threads/{thread_id}/tasks/{operation_id}"),
    (("POST",), "/api/agent-threads/{thread_id}/queue"),
    (("GET",), "/api/agent-threads/{thread_id}/queue"),
    (("POST",), "/api/agent-threads/{thread_id}/mail/send"),
    (("DELETE",), "/api/agent-threads/{thread_id}/queue/{queue_id}"),
    (("POST",), "/api/agent-threads/{thread_id}/tasks/{operation_id}/pause"),
    (("POST",), "/api/agent-threads/{thread_id}/tasks/{operation_id}/resume"),
    (("POST",), "/api/agent-threads/{thread_id}/tasks/{operation_id}/limit-resume/decline"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/limit-resume/decline"),
    (("GET",), "/api/providers/limit-resume"),
    (("PUT",), "/api/providers/limit-resume"),
    (("POST",), "/api/agent-threads/{thread_id}/tasks/{operation_id}/retry"),
    (("POST",), "/api/agent-threads/{thread_id}/tasks/{operation_id}/steer"),
    (("GET",), "/api/agent-threads/{thread_id}/artifact-list"),
    (("GET",), "/api/agent-threads/{thread_id}/artifacts/{artifact_id}/state"),
    (
        ("GET", "HEAD"),
        "/api/agent-threads/{thread_id}/tasks/{operation_id}/artifacts/{artifact_id}/{action}",
    ),
    (("POST",), "/api/agent-threads/{thread_id}/voice-entries"),
    (("GET",), "/api/agent-threads/{thread_id}/memory"),
    (("GET",), "/api/agent-threads/{thread_id}/schedules"),
    (("GET",), "/api/agent-threads/{thread_id}/watchers"),
    (("POST",), "/api/agent-threads/{thread_id}/watchers/{watcher_id}/cancel"),
    (("DELETE",), "/api/agent-threads/{thread_id}/schedules/{schedule_id}"),
    (("POST",), "/api/agent-threads/{thread_id}/schedules/{schedule_id}/enable"),
    (("POST",), "/api/agent-threads/{thread_id}/schedules/{schedule_id}/pause"),
    (("POST",), "/api/agent-threads/{thread_id}/schedules/{schedule_id}/resume"),
    (("GET",), "/api/agent-threads/{thread_id}/comment-threads"),
    (("POST",), "/api/agent-threads/{thread_id}/comment-threads"),
    (("GET",), "/api/agent-threads/{thread_id}/comment-threads/{comment_id}"),
    (("POST",), "/api/agent-threads/{thread_id}/comment-threads/{comment_id}/posts"),
    (("POST",), "/api/agent-threads/{thread_id}/comment-threads/{comment_id}/resolve"),
    (("POST",), "/api/agent-threads/{thread_id}/comment-threads/{comment_id}/reopen"),
    (("POST",), "/api/approval-cards/{question_id}"),
    (("POST",), "/api/approval-cards/proposals/{project_id}/{proposal_id:path}"),
    (("GET",), "/api/projects/{project_id}/client-requests/{key}"),
    (("POST",), "/api/projects"),
    (("POST",), "/api/project-setup/preflight"),
    (("POST",), "/api/project-setup/create"),
    (("GET",), "/api/project-groups"),
    (("POST",), "/api/project-groups"),
    (("PATCH",), "/api/project-groups/{group_id}"),
    (("DELETE",), "/api/project-groups/{group_id}"),
    (("POST",), "/api/project-provisioning/requests"),
    (("GET",), "/api/project-provisioning/requests"),
    (("GET",), "/api/project-provisioning/requests/{request_id}"),
    (("POST",), "/api/project-provisioning/requests/{request_id}/setup"),
    (("POST",), "/api/project-provisioning/requests/{request_id}/cancel"),
    (("POST",), "/api/project-provisioning/requests/{request_id}/complete"),
    (("POST",), "/api/projects/{project_id}/repository-requests"),
    (("POST",), "/api/projects/{project_id}/repositories"),
    (("PUT",), "/api/projects/{project_id}/repositories/{alias}/writable"),
    (("POST",), "/api/project-transfers/incoming-provisioning-requests"),
    (("GET",), "/api/project-transfers/incoming-provisioning-requests"),
    (
        ("GET",),
        "/api/project-transfers/incoming-provisioning-requests/{request_id}",
    ),
    (("POST",), "/api/project-transfers/source-requests"),
    (("POST",), "/api/project-transfers/target-requests"),
    (("GET",), "/api/project-transfers/requests"),
    (("GET",), "/api/project-transfers/requests/{request_id}"),
    (("POST",), "/api/project-transfers/source-requests/{request_id}/link"),
    (("POST",), "/api/project-transfers/target-requests/{request_id}/admit"),
    (("POST",), "/api/project-transfers/source-requests/{request_id}/target-admission"),
    (("GET",), "/api/project-transfers/source-requests/{request_id}/release-boundary"),
    (("POST",), "/api/project-transfers/source-requests/{request_id}/release"),
    (("POST",), "/api/project-transfers/target-requests/{request_id}/restore-reentry"),
    (("POST",), "/api/project-transfers/target-requests/{request_id}/source-release"),
    (("POST",), "/api/project-transfers/requests/{request_id}/archive"),
    (
        ("GET",),
        "/api/native/project-transfers/source-requests/{request_id}/archive",
    ),
    (
        ("POST",),
        "/api/native/project-transfers/target-requests/{request_id}/cleanup-acknowledgment",
    ),
    (
        ("POST",),
        "/api/native/project-transfers/source-requests/{request_id}/target-activation-proof",
    ),
    (
        ("GET",),
        "/api/native/project-transfers/target-requests/{request_id}/activation-proof",
    ),
    (("DELETE",), "/api/projects/{project_id}/caches/all"),
    (("GET",), "/api/projects/{project_id}/experiment-episodes"),
    (("GET",), "/api/skills"),
    (("GET",), "/api/skills/{kind}/{package_id}"),
    (("DELETE",), "/api/projects/{project_id}"),
    (("GET",), "/api/projects/{project_id}"),
    (("PUT",), "/api/projects/{project_id}/group"),
    (("GET",), "/api/projects/{project_id}/deletion-preview"),
    (("GET",), "/api/projects/{project_id}/members"),
    (("POST",), "/api/projects/{project_id}/invitations"),
    (("POST",), "/api/projects/{project_id}/leave"),
    (("GET",), "/api/projects/{project_id}/cached"),
    (("GET",), "/api/projects/{project_id}/readiness"),
    (("GET",), "/api/projects/{project_id}/graph"),
    (("GET",), "/api/projects/{project_id}/graph/changes"),
    (("GET",), "/api/projects/{project_id}/revision"),
    (("HEAD",), "/api/projects/{project_id}/repositories/files/preview"),
    (("GET",), "/api/projects/{project_id}/repositories/files/preview"),
    (("PUT",), "/api/projects/{project_id}/settings"),
    (("POST",), "/api/projects/{project_id}/machines"),
    (("DELETE",), "/api/projects/{project_id}/machines/{machine_id}"),
    (("POST",), "/api/projects/{project_id}/machines/{machine_id}/compute/check"),
    (("GET",), "/api/projects/{project_id}/machines/{machine_id}/browser"),
    (("GET",), "/api/projects/{project_id}/chat-display"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/browser"),
    (("PUT",), "/api/projects/{project_id}/chats/{chat_id}/browser"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/archive"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/branch"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/title"),
    (("GET",), "/api/projects/{project_id}/chat-reads"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/read"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/pin"),
    (("GET",), "/api/projects/{project_id}/history"),
    (("GET",), "/api/projects/{project_id}/history/summaries"),
    (("GET",), "/api/projects/{project_id}/sources"),
    (("GET",), "/api/projects/{project_id}/graph-edit-options"),
    (("GET",), "/api/projects/{project_id}/graph-refs"),
    (("POST",), "/api/projects/{project_id}/graph-refs"),
    (("POST",), "/api/projects/{project_id}/graph-refs/{branch_id}/merge"),
    (("GET",), "/api/projects/{project_id}/graph-refs/{branch_id}/merge-preview"),
    (("PUT",), "/api/projects/{project_id}/graph-refs/{branch_id}/name"),
    (("PUT",), "/api/projects/{project_id}/graph-refs/{branch_id}/archived"),
    (("POST",), "/api/projects/{project_id}/sync"),
    (("GET",), "/api/projects/{project_id}/transition-manifest"),
    (("POST",), "/api/projects/{project_id}/sync/preview"),
    (("DELETE",), "/api/projects/{project_id}/caches"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/attachments"),
    (("DELETE",), "/api/projects/{project_id}/chats/{chat_id}/attachments/{attachment_id}"),
    (("POST",), "/api/projects/{project_id}/tasks/{kind}"),
    (("POST",), "/api/projects/{project_id}/experiments/{node_id:path}/run"),
    (("GET",), "/api/projects/{project_id}/tasks"),
    (("GET",), "/api/projects/{project_id}/usage"),
    (("GET",), "/api/projects/{project_id}/consolidation"),
    (("PUT",), "/api/projects/{project_id}/consolidation/schedule"),
    (("DELETE",), "/api/projects/{project_id}/consolidation/schedule"),
    (("POST",), "/api/projects/{project_id}/consolidation/runs/{run_id}/keep"),
    (("POST",), "/api/projects/{project_id}/consolidation/runs/{run_id}/dismiss"),
    (("POST",), "/api/projects/{project_id}/consolidation/evidence-flags/{flag_id}/dismiss"),
    (("POST",), "/api/projects/{project_id}/consolidation/evidence-flags/{flag_id}/address"),
    (("POST",), "/api/projects/{project_id}/consolidation/evidence-flags/address"),
    (("POST",), "/api/projects/{project_id}/proposals/{proposal_id:path}/refresh"),
    (("POST",), "/api/projects/{project_id}/proposals/{proposal_id:path}/park"),
    (("POST",), "/api/projects/{project_id}/edges/{edge_id:path}/refresh"),
    (("GET",), "/api/projects/{project_id}/research-views"),
    (("POST",), "/api/projects/{project_id}/research-views"),
    (("DELETE",), "/api/projects/{project_id}/research-views/{artifact_id}"),
    (("GET",), "/api/projects/{project_id}/watchers"),
    (("POST",), "/api/projects/{project_id}/watchers/{watcher_id}/cancel"),
    (("POST",), "/api/projects/{project_id}/watchers/{watcher_id}/stop"),
    (("POST",), "/api/projects/{project_id}/experiments/{node_id:path}/stop"),
    (("GET",), "/api/projects/{project_id}/chats"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/questions"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/cards"),
    (("GET",), "/api/projects/{project_id}/cards"),
    (("POST",), "/api/projects/{project_id}/questions/{question_id}/answer"),
    (("POST",), "/api/projects/{project_id}/questions/{question_id}/dismiss"),
    (("POST",), "/api/projects/{project_id}/questions/{question_id}/send-back"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/worktree"),
    (("DELETE",), "/api/projects/{project_id}/chats/{chat_id}/worktree"),
    (("GET",), "/api/projects/{project_id}/episodes"),
    (("POST",), "/api/projects/{project_id}/episodes"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/archive"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/stop"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/merge"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/merge-preview"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/cleanup"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/continue"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/questions"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/messages"),
    (("POST",), "/api/projects/{project_id}/episodes/{episode_id}/messages"),
    (("HEAD",), "/api/projects/{project_id}/episodes/{episode_id}/report/content"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/report/content"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/timeline"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/timeline/text/{text_ref}"),
    (("HEAD",), "/api/projects/{project_id}/episodes/{episode_id}/report/preview"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/report/preview"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/report/viewer"),
    (("GET",), "/api/projects/{project_id}/result-views"),
    (("GET",), "/api/projects/{project_id}/artifacts"),
    (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/state"),
    (("GET",), "/api/projects/{project_id}/episodes/{episode_id}/artifacts"),
    (("HEAD",), "/api/projects/{project_id}/artifacts/{artifact_id}/content"),
    (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/content"),
    (("HEAD",), "/api/projects/{project_id}/artifacts/{artifact_id}/viewer"),
    (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/viewer"),
    (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/versions/{version_id}/live"),
    (("HEAD",), "/api/projects/{project_id}/artifacts/{artifact_id}/download"),
    (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/download"),
    (("POST",), "/api/projects/{project_id}/artifacts/{artifact_id}/keep"),
    (("PATCH",), "/api/projects/{project_id}/artifacts/{artifact_id}"),
    (("DELETE",), "/api/projects/{project_id}/artifacts/{artifact_id}"),
    (("POST",), "/api/projects/{project_id}/artifacts/{artifact_id}/comments"),
    (("GET",), "/api/projects/{project_id}/comment-threads"),
    (("POST",), "/api/projects/{project_id}/comment-threads"),
    (("GET",), "/api/projects/{project_id}/comment-threads/{thread_id}"),
    (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/posts"),
    (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/resolve"),
    (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/reopen"),
    (("GET",), "/api/projects/{project_id}/comment-mentions"),
    (("POST",), "/api/projects/{project_id}/share-links"),
    (("POST",), "/api/share-links/resolve"),
    (("GET",), "/open"),
    (("POST",), "/api/projects/{project_id}/artifacts/{artifact_id}/undo"),
    (("HEAD",), "/api/projects/{project_id}/result-views/{view_id}/preview"),
    (("GET",), "/api/projects/{project_id}/result-views/{view_id}/preview"),
    (("POST",), "/api/projects/{project_id}/result-views/{view_id}/keep"),
    (("GET",), "/api/projects/{project_id}/tasks/{operation_id}"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/steer"),
    (("HEAD",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/content"),
    (("GET",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/content"),
    (("HEAD",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/preview"),
    (("GET",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/preview"),
    (("HEAD",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/download"),
    (("GET",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/download"),
    (("GET",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/viewer"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/artifacts/{artifact_id}/keep"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/pause"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/resume"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/repair-graph-update"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/apply-graph-update-again"),
    (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/retry"),
    (("DELETE",), "/api/projects/{project_id}/paper/files/{file_id}"),
    (("GET",), "/api/paper-assets/typst/{asset}"),
    (("GET",), "/api/projects/{project_id}/paper/compile/{compile_id}/pdf"),
    (("GET",), "/api/projects/{project_id}/paper/engines"),
    (("GET",), "/api/projects/{project_id}/paper/files/{file_id}/raw"),
    (("GET",), "/api/projects/{project_id}/paper/files/{file_id}/preview"),
    (("GET",), "/api/projects/{project_id}/paper/files/{file_id}/preview/state"),
    (("GET",), "/api/projects/{project_id}/paper/files/{file_id}/preview/content"),
    (("GET",), "/api/projects/{project_id}/paper/folders/archive"),
    (("DELETE",), "/api/projects/{project_id}/paper/history/{version_id}"),
    (("GET",), "/api/projects/{project_id}/paper/history"),
    (("GET",), "/api/projects/{project_id}/paper/history/{version_id}/files/{file_id}"),
    (("GET",), "/api/projects/{project_id}/paper/tree"),
    (("POST",), "/api/projects/{project_id}/paper/compile"),
    (("POST",), "/api/projects/{project_id}/paper/engines/{name}/install"),
    (("POST",), "/api/projects/{project_id}/paper/files"),
    (("POST",), "/api/projects/{project_id}/paper/files/{file_id}/rename"),
    (("POST",), "/api/projects/{project_id}/paper/folders/delete"),
    (("POST",), "/api/projects/{project_id}/paper/folders/rename"),
    (("POST",), "/api/projects/{project_id}/paper/history"),
    (("POST",), "/api/projects/{project_id}/paper/history/{version_id}/restore"),
    (("GET",), "/api/projects/{project_id}/paper/git"),
    (("POST",), "/api/projects/{project_id}/paper/git/key"),
    (("POST",), "/api/projects/{project_id}/paper/git/link"),
    (("GET",), "/api/projects/{project_id}/paper/git/folders"),
    (("DELETE",), "/api/projects/{project_id}/paper/git"),
    (("POST",), "/api/projects/{project_id}/paper/git/fetch"),
    (("GET",), "/api/projects/{project_id}/paper/git/changes"),
    (("GET",), "/api/projects/{project_id}/paper/git/changes/diff"),
    (("GET",), "/api/projects/{project_id}/paper/git/branches"),
    (("POST",), "/api/projects/{project_id}/paper/git/branch"),
    (("POST",), "/api/projects/{project_id}/paper/git/push"),
    (("GET",), "/api/projects/{project_id}/paper/export/arxiv"),
    (("POST",), "/api/projects/{project_id}/paper/uploads"),
    (("PUT",), "/api/projects/{project_id}/paper/files/{file_id}/content"),
    (("GET",), "/api/projects/{project_id}/paper/turns/{operation_id}"),
    (("GET",), "/api/projects/{project_id}/paper/turns/{operation_id}/file"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/files"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/search"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/file"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/view"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/content"),
    (("HEAD",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/content"),
    (("PUT",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/file"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/changes"),
    (("GET",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/diff"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/stage"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/unstage"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/commit"),
    (("POST",), "/api/projects/{project_id}/chats/{chat_id}/code/{alias}/remote/{action}"),
    (("GET",), "/api/projects/{project_id}/repositories/code"),
    (("GET",), "/api/projects/{project_id}/repositories/code/{alias}/files"),
    (("GET",), "/api/projects/{project_id}/repositories/code/{alias}/search"),
    (("GET",), "/api/projects/{project_id}/repositories/code/{alias}/file"),
    (("GET",), "/api/projects/{project_id}/repositories/code/{alias}/view"),
    (("GET",), "/api/projects/{project_id}/repositories/code/{alias}/content"),
    (("HEAD",), "/api/projects/{project_id}/repositories/code/{alias}/content"),
    (("DELETE",), "/api/projects/{project_id}/terminals/{session_id}"),
    (("GET",), "/api/projects/{project_id}/terminals"),
    (("GET",), "/api/projects/{project_id}/terminals/repositories"),
    (("POST",), "/api/projects/{project_id}/terminals"),
    (("POST",), "/api/projects/{project_id}/terminals/probe"),
    (("GET",), "/api/machine-power"),
    (("PUT",), "/api/machine-power"),
    (("POST",), "/api/machine-power/install"),
    (("POST",), "/api/machine-power/uninstall"),
    (("POST",), "/api/notifications/devices/desktop"),
    (("GET",), "/api/notifications/devices/{device_id}/pending"),
    (("POST",), "/api/notifications/devices/{device_id}/items/{notification_id}"),
    (("GET",), "/api/projects/{project_id}/notifications"),
    (("GET",), "/api/projects/{project_id}/digest"),
    (("POST",), "/api/projects/{project_id}/digest/caught-up"),
    (("PATCH",), "/api/projects/{project_id}/notifications"),
    (("GET",), "/api/notifications/web-push/key"),
    (("POST",), "/api/notifications/devices/web-push"),
    (("DELETE",), "/api/notifications/devices/{device_id}"),
    (("POST",), "/api/notifications/devices/{device_id}/test"),
    (("POST",), "/api/notifications/phone-pairings"),
    (("GET",), "/api/notifications/devices"),
    (("GET",), "/api/projects/{project_id}/bulletin"),
    (("POST",), "/api/projects/{project_id}/bulletin"),
    (("GET",), "/api/projects/{project_id}/bulletin/channels"),
    (("POST",), "/api/projects/{project_id}/bulletin/read"),
    (("PATCH",), "/api/projects/{project_id}/bulletin/{post_id}"),
    (("DELETE",), "/api/projects/{project_id}/bulletin/{post_id}"),
)


_AGENT_PREFIXES = (
    "/api/agent-threads/{thread_id}",
    "/api/projects/{project_id}/chats/{chat_id}",
    "/api/projects/{project_id}",
)

_LEGACY_AGENT_ROUTES: frozenset[RouteEntry] = frozenset(
    {
        (("GET",), "/api/projects/{project_id}/chats/{chat_id}/browser"),
        (("PUT",), "/api/projects/{project_id}/chats/{chat_id}/browser"),
        (("POST",), "/api/projects/{project_id}/chats/{chat_id}/archive"),
        (("POST",), "/api/projects/{project_id}/chats/{chat_id}/branch"),
        (("POST",), "/api/projects/{project_id}/chats/{chat_id}/title"),
        (("POST",), "/api/projects/{project_id}/chats/{chat_id}/read"),
        (("POST",), "/api/projects/{project_id}/chats/{chat_id}/attachments"),
        (("DELETE",), "/api/projects/{project_id}/chats/{chat_id}/attachments/{attachment_id}"),
        (("POST",), "/api/projects/{project_id}/tasks/{kind}"),
        (("GET",), "/api/projects/{project_id}/chats/{chat_id}"),
        (("GET",), "/api/projects/{project_id}/artifacts/{artifact_id}/state"),
        (("GET",), "/api/projects/{project_id}/comment-threads"),
        (("POST",), "/api/projects/{project_id}/comment-threads"),
        (("GET",), "/api/projects/{project_id}/comment-threads/{thread_id}"),
        (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/posts"),
        (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/resolve"),
        (("POST",), "/api/projects/{project_id}/comment-threads/{thread_id}/reopen"),
        (("GET",), "/api/projects/{project_id}/tasks/{operation_id}"),
        (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/steer"),
        (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/pause"),
        (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/resume"),
        (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/limit-resume/decline"),
        (("POST",), "/api/projects/{project_id}/tasks/{operation_id}/retry"),
        (("GET",), "/api/projects/{project_id}/watchers"),
        (("POST",), "/api/projects/{project_id}/watchers/{watcher_id}/cancel"),
    }
)


_PROJECT_INBOX_ROUTES_LISTING_EVERY_CHAT: frozenset[RouteEntry] = frozenset(
    {(("GET",), "/api/projects/{project_id}/cards")}
)


def _duplicated_agent_actions(inventory: Iterable[RouteEntry]) -> frozenset[tuple[str, str]]:
    prefixes: dict[tuple[str, str], set[str]] = defaultdict(set)
    for methods, path in inventory:
        if (methods, path) in _LEGACY_AGENT_ROUTES or (
            methods,
            path,
        ) in _PROJECT_INBOX_ROUTES_LISTING_EVERY_CHAT:
            continue
        prefix = next((item for item in _AGENT_PREFIXES if path.startswith(item + "/")), None)
        if prefix is None:
            continue
        action = re.sub(r"\{[^}]*\}", "{}", path[len(prefix) :])
        for method in methods:
            if method != "HEAD":
                prefixes[(method, action)].add(prefix)
    return frozenset(action for action, found in prefixes.items() if len(found) > 1)


def test_no_new_agent_action_lives_under_two_prefixes(route_app: FastAPI) -> None:
    """Only the frozen compatibility routes may duplicate a canonical agent action."""
    inventory = frozenset(_route_entry(route) for route in _walk_routes(route_app.routes))
    assert not _duplicated_agent_actions(inventory)
    assert inventory >= _LEGACY_AGENT_ROUTES, "delete the retired aliases"
    assert len(_LEGACY_AGENT_ROUTES) <= 26


@pytest.mark.parametrize("action", ["turns", "queue", "archive", "fork", "stop-and-send"])
def test_agent_route_guard_rejects_new_copies(action: str) -> None:
    inventory = (
        (("POST",), f"/api/agent-threads/{{thread_id}}/{action}"),
        (("POST",), f"/api/projects/{{project_id}}/chats/{{chat_id}}/{action}"),
    )
    if action == "archive":
        inventory = (inventory[0], (("POST",), f"/api/projects/{{project_id}}/{action}"))
    assert _duplicated_agent_actions(inventory) == frozenset({("POST", f"/{action}")})


@pytest.mark.parametrize("action", ["pause", "resume", "retry", "steer", "limit-resume/decline"])
def test_legacy_turn_control_is_the_canonical_handler(route_app: FastAPI, action: str) -> None:
    handlers = {
        route.path: route.endpoint
        for route in _walk_routes(route_app.routes)
        if isinstance(route, APIRoute) and route.methods is not None and "POST" in route.methods
    }
    canonical = f"/api/agent-threads/{{thread_id}}/tasks/{{operation_id}}/{action}"
    legacy = f"/api/projects/{{project_id}}/tasks/{{operation_id}}/{action}"
    assert handlers[canonical] is handlers[legacy]


def _walk_routes(routes: Iterable[object]) -> Iterable[object]:
    """Yield actual routes, including routes nested by ``include_router``."""

    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _walk_routes(inner.routes)
        elif hasattr(route, "methods"):
            yield route


def _route_entry(route: Any) -> RouteEntry:
    methods = tuple(sorted(route.methods))
    return methods, route.path


@pytest.fixture
def route_app(manifest, tmp_path: Path) -> FastAPI:
    return create_named_app(str(manifest.path), data_dir=tmp_path / "route-inventory")


def test_frozen_route_inventory(route_app: FastAPI) -> None:
    """FastAPI's built-in routes are plain Starlette Routes while application routes are
    APIRoutes, so the count makes the split explicit.
    """
    routes = list(_walk_routes(route_app.routes))
    entries = tuple(_route_entry(route) for route in routes)

    assert len(entries) == len(_FROZEN_ROUTE_INVENTORY)
    assert len(_FROZEN_ROUTE_INVENTORY) == 391
    assert frozenset(entries) == frozenset(_FROZEN_ROUTE_INVENTORY)

    assert sum(isinstance(route, APIRoute) for route in routes) == 387
    assert len(routes) - sum(isinstance(route, APIRoute) for route in routes) == 4
