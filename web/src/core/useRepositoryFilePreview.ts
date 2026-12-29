import { useEffect, useState } from "react";
import { errorMessage } from "./errors";

interface CheckedPreview {
  problem: string | null;
  /** The file's version, from a route that names one. */
  version: string | null;
}

/** Whether the preview route can render `url`: null while it answers, then a problem or
 *  none. The route's HEAD validates the same window GET renders; null asks nothing. A
 *  new `revision` asks again, keeping the last answer meanwhile. */
export function useRepositoryFilePreview(url: string | null, revision = ""): CheckedPreview | null {
  const [checked, setChecked] = useState<(CheckedPreview & { url: string }) | null>(null);
  useEffect(() => {
    if (!url) return;
    let current = true;
    fetch(url, { method: "HEAD", credentials: "same-origin" }).then(
      (response) =>
        current &&
        setChecked({
          url,
          problem: response.ok ? null : `This file cannot be shown (${response.status}).`,
          version: response.headers.get("etag"),
        }),
      (failure: unknown) =>
        current && setChecked({ url, problem: errorMessage(failure), version: null }),
    );
    return () => {
      current = false;
    };
  }, [url, revision]);
  return checked?.url === url ? checked : null;
}
