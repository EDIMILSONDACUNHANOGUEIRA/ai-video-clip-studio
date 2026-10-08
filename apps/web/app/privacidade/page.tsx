import { LegalPage, Section } from "@/components/legal-page";

export const metadata = { title: "Política de Privacidade · ClipStudio" };

export default function Privacy() {
  return <LegalPage title="Política de Privacidade" version="2026-10-08">
    <p>Esta Política explica como [RAZÃO SOCIAL], CNPJ [CNPJ] (&quot;nós&quot;), controladora dos dados, trata os dados pessoais de quem usa o ClipStudio, conforme a Lei Geral de Proteção de Dados (Lei 13.709/2018, LGPD).</p>
    <Section title="1. Dados que tratamos">
      <ul>
        <li><b>Conta:</b> e-mail, a senha guardada apenas como resumo criptográfico (não conseguimos lê-la), data de criação, confirmação do e-mail e a versão dos Termos que você aceitou.</li>
        <li><b>Conteúdo:</b> os vídeos e áudios que você envia ou importa, as transcrições, os cortes e as edições. Podem conter a sua voz, a sua imagem e a de outras pessoas.</li>
        <li><b>Uso:</b> tempo de processamento, armazenamento usado e o plano, para aplicar os limites.</li>
        <li><b>Segurança:</b> endereço IP e registros técnicos, usados para limitar tentativas de acesso e investigar abusos. Os contadores de tentativas guardam apenas um resumo do IP e do e-mail.</li>
        <li><b>Cookies:</b> usamos apenas o cookie de sessão, essencial para manter você conectado. Não usamos cookies de publicidade.</li>
      </ul>
    </Section>
    <Section title="2. Para que usamos e com que base legal">
      <ul>
        <li>Prestar o serviço que você contratou (execução de contrato): guardar e processar o conteúdo, gerar os cortes, enviar os e-mails da conta.</li>
        <li>Proteger a conta e o serviço (legítimo interesse e cumprimento de obrigação legal): limitar tentativas, verificar que não é um robô, guardar registros de acesso pelo prazo do Marco Civil da Internet.</li>
        <li>Enviar ofertas e novidades (consentimento): só se você concordar, com link para cancelar em cada mensagem.</li>
      </ul>
    </Section>
    <Section title="3. Com quem compartilhamos">
      <p>Não vendemos dados. Compartilhamos apenas com fornecedores que operam o serviço em nosso nome, sob contrato: hospedagem e armazenamento ([PROVEDOR DE HOSPEDAGEM]), envio de e-mails (Resend), verificação contra robôs (Cloudflare Turnstile) e, quando houver planos pagos, o processador de pagamentos (Stripe). Alguns ficam fora do Brasil; nesses casos a transferência segue as salvaguardas da LGPD.</p>
    </Section>
    <Section title="4. Por quanto tempo guardamos">
      <ul>
        <li>Conta: enquanto ela existir. Ao excluir a conta, apagamos e-mail, senha, projetos e arquivos.</li>
        <li>Vídeos e cortes: pelo prazo do plano, depois são apagados automaticamente.</li>
        <li>Registros de uso e de pagamento: pelo prazo exigido pela lei fiscal e contábil, sem dados que identifiquem você após a exclusão da conta.</li>
        <li>Registros de acesso: 6 meses, como exige o Marco Civil da Internet.</li>
      </ul>
    </Section>
    <Section title="5. Seus direitos">
      <p>Você pode, a qualquer momento: confirmar se tratamos seus dados e acessá-los; corrigir dados; pedir a portabilidade (botão &quot;Baixar meus dados&quot; em &quot;Minha conta&quot;); pedir a exclusão (botão &quot;Excluir minha conta&quot;); saber com quem compartilhamos; e revogar o consentimento para ofertas. Para outros pedidos, escreva para o encarregado: [NOME DO ENCARREGADO], [E-MAIL DO ENCARREGADO]. Você também pode reclamar à Autoridade Nacional de Proteção de Dados (ANPD).</p>
    </Section>
    <Section title="6. Segurança">
      <p>Usamos conexão criptografada (HTTPS), senhas guardadas com scrypt, links de uso único com validade curta, isolamento entre as contas, limites de tentativas e verificação contra robôs. Nenhum sistema é totalmente imune; se houver um incidente que possa causar risco relevante a você, avisaremos você e a ANPD.</p>
    </Section>
    <Section title="7. Crianças e adolescentes">
      <p>O ClipStudio não é destinado a menores de 18 anos sem autorização do responsável legal.</p>
    </Section>
    <Section title="8. Mudanças">
      <p>Podemos atualizar esta Política; a versão e a data ficam no topo da página, e mudanças relevantes serão avisadas por e-mail ou no site.</p>
    </Section>
  </LegalPage>;
}
