import type { ReactNode } from "react";

export const AVATAR_TONES = 6;

/** The same id always picks the same one of `count` looks. */
export function stablePick(id: string, count: number): number {
  let hash = 0;
  for (const char of id) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash % count;
}

/** A person's tone follows their user id, so they look the same on every surface. */
export function avatarTone(userId: string): number {
  return stablePick(userId, AVATAR_TONES);
}

export function initialOf(displayName: string): string {
  return Array.from(displayName.trim())[0]?.toLocaleUpperCase() ?? "?";
}

export function Avatar({
  userId,
  name,
  className = "",
  children,
}: {
  userId: string;
  name: string;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <span
      className={`landing-identity-avatar ${className}`.trim()}
      data-avatar-tone={avatarTone(userId)}
      aria-hidden="true"
    >
      {children ?? initialOf(name)}
    </span>
  );
}
