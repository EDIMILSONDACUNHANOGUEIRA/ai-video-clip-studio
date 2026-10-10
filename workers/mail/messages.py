"""The account emails (docs/ACCOUNTS.md), in Portuguese.

The API queues a ``MailRequest``; this module turns it into a message. Nothing in a header comes from
free text (subjects are fixed, recipients are validated addresses) and every value placed in the HTML
part is escaped. Links carry the single-use token in the fragment (``#token=``), which browsers never
send to a server, so it does not reach access logs or the Referer header.
"""

from __future__ import annotations

import re
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from html import escape
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.core.email_address import is_email, mask

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
Kind = Literal["verify_email", "reset_password", "password_changed", "change_email", "email_changed",
               "account_deleted", "retention_notice", "reengagement"]
WITH_TOKEN = {"verify_email", "reset_password", "change_email"}
LINKS = {"verify_email": "/conta/confirmar", "reset_password": "/conta/redefinir", "change_email": "/conta/novo-email"}


class MailRequest(BaseModel):
    """What the API sends to the mail worker; anything else is refused before composing."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    kind: Kind
    to: str = Field(max_length=320)
    token: str | None = None
    new_email: str | None = Field(default=None, max_length=320)
    expires_minutes: int | None = Field(default=None, ge=1, le=7 * 24 * 60)
    retention_deadline: str | None = Field(default=None, max_length=40)
    offer_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    offer_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    open_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    unsubscribe_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    campaign_subject: str | None = Field(default=None, min_length=3, max_length=120)
    campaign_body: str | None = Field(default=None, min_length=10, max_length=2500)

    @field_validator("campaign_subject")
    @classmethod
    def plain_subject(cls, value):
        if value is not None and any(ord(char) < 32 for char in value):
            raise ValueError("Invalid subject")
        return value

    @field_validator("retention_deadline")
    @classmethod
    def deadline_format(cls, value):
        if value is not None:
            from datetime import datetime

            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError("Retention deadline needs a timezone")
        return value

    @field_validator("to", "new_email")
    @classmethod
    def address(cls, value):
        if value is not None and not is_email(value):
            raise ValueError("Invalid address")
        return value

    @field_validator("token")
    @classmethod
    def token_format(cls, value):
        if value is not None and not TOKEN.fullmatch(value):
            raise ValueError("Invalid token")
        return value

    @model_validator(mode="after")
    def fields_of_kind(self):
        if (self.kind in WITH_TOKEN) != (self.token is not None) or (self.kind in WITH_TOKEN) != (
            self.expires_minutes is not None
        ):
            raise ValueError("Token and lifetime belong to link emails only")
        if (self.kind == "email_changed") != (self.new_email is not None):
            raise ValueError("Only the change notice names the new address")
        if (self.kind == "retention_notice") != (self.retention_deadline is not None):
            raise ValueError("Only the retention notice has a deadline")
        campaign = (self.offer_id, self.offer_token, self.open_token, self.unsubscribe_token,
                    self.campaign_subject, self.campaign_body)
        if self.kind == "reengagement":
            if any(value is None for value in campaign):
                raise ValueError("Campaign links and plain-text content are required")
        elif any(value is not None for value in campaign):
            raise ValueError("Campaign fields belong to campaign emails only")
        return self


def _lifetime(minutes: int) -> str:
    if minutes % (24 * 60) == 0:
        days = minutes // (24 * 60)
        return "1 dia" if days == 1 else f"{days} dias"
    if minutes % 60 == 0:
        hours = minutes // 60
        return "1 hora" if hours == 1 else f"{hours} horas"
    return f"{minutes} minutos"


def _content(request: MailRequest, brand: str, base_url: str) -> tuple[str, list[str], tuple[str, str] | None]:
    """(subject, paragraphs, (button label, link) or None). Paragraphs are plain text."""
    link = f"{base_url}{LINKS[request.kind]}#token={request.token}" if request.kind in WITH_TOKEN else None
    once = (f"O link vale por {_lifetime(request.expires_minutes)} e funciona uma única vez."
            if request.expires_minutes else "")
    if request.kind == "reengagement":
        link = (f"{base_url}/oferta#offer={request.offer_id}&token={request.offer_token}"
                f"&open={request.open_token}")
        unsubscribe = f"{base_url}/descadastrar#offer={request.offer_id}&token={request.unsubscribe_token}"
        return (request.campaign_subject, [request.campaign_body,
                "Você recebe esta oferta porque autorizou mensagens promocionais nas preferências da sua conta.",
                f"Para parar de receber ofertas: {unsubscribe}"], ("Ver minha oferta", link))
    if request.kind == "verify_email":
        return (f"Confirme seu e-mail no {brand}", [
            f"Recebemos um cadastro no {brand} com este endereço. Para confirmar que o e-mail é seu e "
            "começar a editar seus vídeos, use o botão abaixo.", once,
            "Se você não criou esta conta, ignore esta mensagem: nada será feito com este endereço.",
        ], ("Confirmar e-mail", link))
    if request.kind == "reset_password":
        return (f"Redefinição de senha do {brand}", [
            "Recebemos um pedido para redefinir a senha da sua conta. Para escolher uma nova senha, use o "
            "botão abaixo.", once,
            "Se você não pediu a redefinição, ignore esta mensagem: a sua senha atual continua valendo.",
        ], ("Escolher nova senha", link))
    if request.kind == "change_email":
        return (f"Confirme seu novo e-mail no {brand}", [
            f"Recebemos um pedido para usar este endereço na sua conta do {brand}. Para confirmar a troca, "
            "use o botão abaixo.", once,
            "Se você não pediu a troca, ignore esta mensagem: o e-mail da conta não muda.",
        ], ("Confirmar novo e-mail", link))
    if request.kind == "password_changed":
        return (f"Sua senha do {brand} foi alterada", [
            "A senha da sua conta acabou de ser alterada e as sessões abertas em outros aparelhos foram "
            "encerradas.",
            f"Se foi você, não precisa fazer nada. Se não foi você, peça uma nova senha agora em {base_url} "
            "(opção \"Esqueci minha senha\") e fale com o suporte.",
        ], None)
    if request.kind == "email_changed":
        return (f"O e-mail da sua conta do {brand} foi alterado", [
            f"O e-mail da sua conta foi alterado para {mask(request.new_email)}. As sessões abertas foram "
            "encerradas.",
            "Se não foi você, fale com o suporte imediatamente respondendo a esta mensagem.",
        ], None)
    if request.kind == "retention_notice":
        return (f"Baixe seus arquivos antes da expiração no {brand}", [
            f"Um arquivo do seu projeto expira em {request.retention_deadline} (horário UTC).",
            "Baixe seus resultados antes do prazo. O original é mantido por 48 horas e as edições por 7 dias, "
            "conforme a política ativada nesta instalação. A expiração da fonte preserva os cortes ainda disponíveis.",
        ], ("Ver arquivos e baixar", f"{base_url}/planos"))
    return (f"Sua conta do {brand} foi excluída", [
        f"Recebemos o seu pedido: a sua conta do {brand} foi desativada e os seus projetos, vídeos e cortes "
        "estão sendo apagados. Em seguida o e-mail e a senha são removidos dos nossos registros.",
        "Se não foi você, fale com o suporte imediatamente respondendo a esta mensagem.",
    ], None)


def compose(request: MailRequest, *, sender: str, base_url: str, brand: str = "ClipStudio") -> EmailMessage:
    subject, paragraphs, action = _content(request, brand, base_url)
    paragraphs = [text for text in paragraphs if text]
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = request.to
    message["Date"] = formatdate(usegmt=True)
    domain = parseaddr(sender)[1].rpartition("@")[2] or "localhost"
    message["Message-ID"] = make_msgid(domain=domain)
    message["Auto-Submitted"] = "auto-generated"  # transactional: no vacation replies
    if request.kind == "reengagement":
        unsubscribe = f"{base_url}/descadastrar#offer={request.offer_id}&token={request.unsubscribe_token}"
        message["List-Unsubscribe"] = f"<{unsubscribe}>"
    # The first paragraph explains, then comes the link, then the lifetime and the warnings.
    text = ["Olá!", "", paragraphs[0], ""]
    if action:
        text += [f"{action[0]}: {action[1]}", ""]
    for paragraph in paragraphs[1:]:
        text += [paragraph, ""]
    text += [f"Equipe {brand}"]
    message.set_content("\n".join(text))
    button = ""
    if action:
        button = (f'<p style="margin:24px 0"><a href="{escape(action[1])}" style="background:#5b2be0;color:#ffffff;'
                  f'padding:12px 20px;border-radius:8px;text-decoration:none;font-weight:600">{escape(action[0])}</a></p>'
                  f'<p style="font-size:13px;color:#555">Se o botão não funcionar, copie este endereço no navegador:'
                  f'<br>{escape(action[1])}</p>')
    body = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs[:1]) + button + "".join(
        f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs[1:])
    if request.kind == "reengagement":
        body += f'<p><a href="{escape(unsubscribe)}">Não receber mais ofertas</a></p>'
    message.add_alternative(
        '<!doctype html><html lang="pt-BR"><body style="font-family:Arial,Helvetica,sans-serif;color:#1d1d1f;'
        f'line-height:1.5;max-width:560px;margin:auto;padding:24px"><p>Olá!</p>{body}'
        f'<p>Equipe {escape(brand)}</p></body></html>',
        subtype="html",
    )
    return message
