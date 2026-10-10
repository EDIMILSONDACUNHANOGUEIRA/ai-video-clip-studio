"use client";

import {useEffect, useState} from "react";
import Link from "next/link";
import {api} from "@/lib/api";
import type {AccountInfo} from "@/lib/types";
import {AccountActivity} from "./account-activity";

export function CloudNavigation({account}: {account: AccountInfo}) {
  const [administration, setAdministration] = useState<{accountId: string; enabled: boolean} | null>(null);
  useEffect(() => {
    if (account.deployment_mode !== "cloud" || account.role !== "admin" || account.email_verified === false) return;
    const controller = new AbortController();
    void api<{enabled: boolean}>("/v1/admin/config", {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setAdministration({accountId: account.id, enabled: value.enabled});})
      .catch(() => undefined);
    return () => controller.abort();
  }, [account.id, account.deployment_mode, account.role, account.email_verified]);
  if (account.deployment_mode !== "cloud" || account.email_verified === false) return null;
  return <>
    <AccountActivity accountId={account.id}/>
    <nav aria-label="Sua assinatura e administração">
      <Link className="nav-link" href="/planos">Planos e assinatura</Link>
      {administration?.accountId === account.id && administration.enabled && account.role === "admin"
        && <Link className="nav-link" href="/administracao">Administração</Link>}
    </nav>
  </>;
}
