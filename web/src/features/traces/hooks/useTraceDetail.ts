import { useCallback, useEffect, useState } from "react";
import type { TraceBlobName, TraceDetail } from "../../../api/contracts";
import { getTrace, getTraceBlob } from "../api";

export function useTraceDetail(traceId: string | null) {
  const [detail, setDetail] = useState<TraceDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [blobs, setBlobs] = useState<Partial<Record<TraceBlobName, unknown>>>({});
  const [blobLoading, setBlobLoading] = useState<TraceBlobName | null>(null);
  const [blobErrors, setBlobErrors] = useState<Partial<Record<TraceBlobName, unknown>>>({});

  useEffect(() => {
    if (!traceId) { setDetail(null); return; }
    let active = true;
    setLoading(true);
    setDetail(null);
    setBlobs({});
    setBlobErrors({});
    getTrace(traceId).then((value) => {
      if (active) { setDetail(value); setError(null); }
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [traceId]);

  const loadBlob = useCallback(async (name: TraceBlobName) => {
    if (!traceId || blobs[name] !== undefined || blobLoading) return;
    setBlobLoading(name);
    try {
      const response = await getTraceBlob(traceId, name);
      setBlobs((current) => ({ ...current, [name]: response.value }));
      setBlobErrors((current) => ({ ...current, [name]: null }));
    } catch (reason) {
      setBlobErrors((current) => ({ ...current, [name]: reason }));
    } finally {
      setBlobLoading(null);
    }
  }, [traceId, blobs, blobLoading]);

  return { detail, loading, error, blobs, blobLoading, blobErrors, loadBlob };
}
