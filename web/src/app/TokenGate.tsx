import { KeyRound, LockKeyhole, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/ui";

export function TokenGate({ onLogin }: { hasSavedToken: boolean; onLogin: (token: string) => Promise<void> }) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!token.trim()) return;
    setBusy(true);
    setError("");
    try {
      await onLogin(token);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Token 校验失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="token-page">
      <section className="token-intro">
        <div className="brand-lockup"><div className="brand-mark">S</div><div><strong>SCML</strong><span>记忆系统控制台</span></div></div>
        <div className="token-hero"><span className="eyebrow">PRIVATE CONTROL PLANE</span><h1>看见每一轮回答，<br />管住每一次改变。</h1><p>对话诊断、用户画像和服务操作，都通过本地管理 API 完成。</p></div>
        <div className="security-note"><ShieldCheck size={18} /><span>Token 仅保存在当前标签页的会话存储中，关闭标签页即清除。</span></div>
      </section>
      <section className="token-card">
        <div className="token-icon"><LockKeyhole size={23} /></div>
        <h2>连接管理 API</h2>
        <p>输入 API 启动时打印的 Token。也可在项目目录的 <code>data/api_token.txt</code> 查看。</p>
        <form onSubmit={submit}>
          <label className="field-label" htmlFor="api-token">API Token</label>
          <div className="token-input"><KeyRound size={17} /><input id="api-token" type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="粘贴 Token" autoComplete="off" autoFocus /></div>
          {error ? <div className="form-error">{error}</div> : null}
          <Button variant="primary" type="submit" loading={busy} disabled={!token.trim()}>验证并进入</Button>
        </form>
        <div className="token-meta"><span className="status-dot success" />默认地址 <code>127.0.0.1:8790</code></div>
      </section>
    </main>
  );
}
