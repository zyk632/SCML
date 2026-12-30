import { useEffect, useState } from "react";
import type { ProfileView } from "../../../api/contracts";
import { useOperations } from "../../ops/hooks/OperationContext";
import { getProfile } from "../api";

export function useProfile(user: string | null) {
  const [profile, setProfile] = useState<ProfileView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [revision, setRevision] = useState(0);
  const { revision: operationRevision } = useOperations();

  useEffect(() => {
    if (!user) { setProfile(null); return; }
    let active = true;
    setLoading(true);
    getProfile(user).then((value) => {
      if (active) { setProfile(value); setError(null); }
    }).catch((reason) => { if (active) setError(reason); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [user, revision, operationRevision]);

  return { profile, loading, error, refresh: () => setRevision((value) => value + 1) };
}
