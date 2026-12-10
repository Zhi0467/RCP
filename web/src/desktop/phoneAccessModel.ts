import { api } from "../core/api";
import type { PhoneAccess, PhoneAccessInvite } from "../core/types";

export const PHONE_ACCESS_POLL_MS = 2500;

export type PhoneAccessView =
  | { kind: "loading" }
  | { kind: "operator" }
  | { kind: "off" }
  | { kind: "setup"; loginUrl: string | null; signedIn: boolean }
  | { kind: "ready" }
  | { kind: "unreachable" };

export function phoneAccessView(access: PhoneAccess | null): PhoneAccessView {
  if (!access) return { kind: "loading" };
  switch (access.status) {
    case "signing_in":
      return { kind: "setup", loginUrl: access.login_url, signedIn: false };
    case "needs_token":
      return { kind: "setup", loginUrl: null, signedIn: true };
    default:
      return { kind: access.status };
  }
}

export function phoneAccessPolls(access: PhoneAccess | null): boolean {
  return access?.status === "signing_in";
}

export function loadPhoneAccess(): Promise<PhoneAccess> {
  return api<PhoneAccess>("/api/team/phone-access");
}

export function startPhoneAccess(): Promise<PhoneAccess> {
  return api<PhoneAccess>("/api/team/phone-access/start", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function savePhoneAccessToken(token: string): Promise<PhoneAccess> {
  return api<PhoneAccess>("/api/team/phone-access/token", {
    method: "PUT",
    body: JSON.stringify({ token }),
  });
}

export function createPhoneAccessInvite(): Promise<PhoneAccessInvite> {
  return api<PhoneAccessInvite>("/api/team/phone-access/invites", {
    method: "POST",
    body: JSON.stringify({}),
  });
}
