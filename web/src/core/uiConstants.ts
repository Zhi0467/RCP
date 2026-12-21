export const NOTICE_TIMEOUT_MS = 3000;
/** The space home re-reads invitations this often, and whenever the window regains focus. */
export const INVITATION_REFRESH_MS = 60_000;
export const CHAT_USER_MESSAGE_COLLAPSE_THRESHOLD = 320;
export const CHAT_SCROLL_BOTTOM_TOLERANCE_PX = 48;
/** How long after the reader's last input a lower chat scroll top counts as their move. */
export const READER_SCROLL_GRACE_MS = 1000;
export const CHAT_ARROW_SCROLL_STEP_PX = 40;
/** How long a chat keeps re-aiming at a revealed line while content around it settles. */
export const CHAT_REVEAL_HOLD_MS = 1500;
/** Listed chats with new replies whose transcripts are read before the member opens them. */
export const CHAT_PREFETCH_TRANSCRIPTS = 5;
/** A thread shows a time divider after a quiet gap this long. */
export const THREAD_TIME_GAP_MINUTES = 30;
export const NODE_DETAIL_RESIZE_MIN_WIDTH = 360;
export const NODE_DETAIL_RESIZE_MIN_HEIGHT = 320;
/** An idempotent task start unanswered this long is shown unsent, with Resend. */
export const IDEMPOTENT_TASK_START_TIMEOUT_MS = 60_000;
/** A remembered "Open in app" offers "Open here" when the app has not taken the link by then. */
export const OPEN_IN_APP_FALLBACK_MS = 1500;
export const PARSED_ANSWER_MEMORY = 2000;
/** Turns an agent window reads at a time; scrolling to the top reads the turns before. */
export const TRANSCRIPT_WINDOW_TURNS = 50;
export const LINK_SCOPE_MEMORY = 16;
/** A card or Running read unanswered this long fails, so the next beat can try again. */
export const DISPLAY_READ_TIMEOUT_MS = 20_000;
