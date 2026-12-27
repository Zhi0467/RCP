import { useEffect, useState } from "react";
import { errorMessage } from "./errors";

/** Whether the preview route can render `url`: null while it answers, then a problem or
 *  none. The route's HEAD validates the same window GET renders; null asks nothing. */
export function useRepositoryFilePreview(url: string | null): { problem: string | null } | null {
  const [checked, setChecked] = useState<{ url: string; problem: string | null } | null>(null);
  useEffect(() => {
    if (!url) return;
    let current = true;
    fetch(url, { method: "HEAD", credentials: "same-origin" }).then(
      (response) =>
        current &&
        setChecked({
          url,
          problem: response.ok ? null : `This file cannot be shown (${response.status}).`,
        }),
      (failure: unknown) => current && setChecked({ url, problem: errorMessage(failure) }),
    );
    return () => {
      current = false;
    };
  }, [url]);
  return checked?.url === url ? checked : null;
}
