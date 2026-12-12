import { episodeEndingLabel } from "../experiments/campaigns";
import type { ChatEpisodeNotice } from "../core/types";

export function EpisodeNotice({ notice }: { notice: ChatEpisodeNotice }) {
  const label =
    notice.kind === "failure"
      ? "Turn failed"
      : notice.ending
        ? episodeEndingLabel(notice.ending)
        : "Ended";
  return (
    <a className="chat-episode-notice" href={notice.link}>
      <span className={`chat-turn-trigger episode ${notice.kind}`}>{label}</span>
      <strong>{notice.title}</strong>
    </a>
  );
}
