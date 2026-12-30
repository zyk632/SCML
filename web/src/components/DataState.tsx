import { AlertCircle, Inbox, LockKeyhole, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { ApiError } from "../api/client";
import { Button, SkeletonRows } from "./ui";

export function DataState({
  loading,
  error,
  empty,
  emptyTitle = "这里还没有数据",
  emptyDescription = "有新数据后会显示在这里。",
  onRetry,
  children,
}: {
  loading: boolean;
  error: unknown;
  empty: boolean;
  emptyTitle?: string;
  emptyDescription?: string;
  onRetry?: () => void;
  children: ReactNode;
}) {
  if (loading) return <SkeletonRows />;
  if (error) {
    const isAuth = error instanceof ApiError && error.status === 401;
    const message = error instanceof Error ? error.message : "加载失败";
    const requestId = error instanceof ApiError ? error.requestId : "";
    return (
      <div className="data-state error-state">
        {isAuth ? <LockKeyhole size={24} /> : <AlertCircle size={24} />}
        <h3>{isAuth ? "没有访问权限" : "这一块没有加载成功"}</h3>
        <p>{message}</p>
        {requestId ? <code>请求 ID：{requestId}</code> : null}
        {onRetry ? <Button onClick={onRetry}><RefreshCw size={14} />重新加载</Button> : null}
      </div>
    );
  }
  if (empty) {
    return <div className="data-state"><Inbox size={25} /><h3>{emptyTitle}</h3><p>{emptyDescription}</p></div>;
  }
  return children;
}
