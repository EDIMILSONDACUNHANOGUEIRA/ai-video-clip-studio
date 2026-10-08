import { LegalPage, Section } from "@/components/legal-page";

export const metadata = { title: "Termos de Uso · ClipStudio" };

export default function Terms() {
  return <LegalPage title="Termos de Uso" version="2026-10-08">
    <p>Estes Termos regulam o uso do ClipStudio, serviço de [RAZÃO SOCIAL], inscrita no CNPJ [CNPJ], com sede em [ENDEREÇO] (&quot;nós&quot;). Ao criar uma conta você declara que leu e aceita estes Termos e a <a href="/privacidade">Política de Privacidade</a>.</p>
    <Section title="1. O serviço">
      <p>O ClipStudio transcreve vídeos, sugere trechos e gera cortes editados com legendas, enquadramento e outros efeitos. As sugestões são feitas por regras e por inteligência artificial e podem conter erros. Pontuações como &quot;potencial editorial&quot; são estimativas: não garantimos visualizações, alcance, viralização nem resultado comercial.</p>
    </Section>
    <Section title="2. Conta">
      <ul>
        <li>Você precisa ter 18 anos ou mais, ou autorização do responsável legal.</li>
        <li>Informe um e-mail que seja seu e mantenha a senha em segredo. Você é responsável pelo que for feito com a sua conta.</li>
        <li>Avise-nos em [E-MAIL DE CONTATO] se suspeitar de uso indevido.</li>
      </ul>
    </Section>
    <Section title="3. Seu conteúdo e sua responsabilidade">
      <p>Você é o único responsável pelos vídeos, áudios, imagens, músicas e textos que enviar ao ClipStudio, inclusive os importados por link (por exemplo, do YouTube ou do Vimeo). Ao enviar ou importar um conteúdo, você declara que:</p>
      <ul>
        <li>é o titular dos direitos ou tem autorização de quem os detém para copiar, editar e publicar aquele conteúdo e os cortes gerados a partir dele;</li>
        <li>tem o consentimento das pessoas que aparecem ou falam no conteúdo, quando a lei exigir;</li>
        <li>respeita os termos de uso da plataforma de onde o conteúdo foi importado.</li>
      </ul>
      <p>Você continua dono do seu conteúdo. Você nos concede apenas a licença necessária para armazená-lo, processá-lo e entregar os resultados a você, pelo tempo em que ele estiver no serviço.</p>
    </Section>
    <Section title="4. Conteúdo proibido">
      <p>É proibido usar o serviço com conteúdo ilegal, que viole direitos autorais ou de imagem, que envolva exploração sexual de menores, discurso de ódio, violência, assédio, fraude, ou que exponha dados pessoais de terceiros sem base legal. Podemos remover o conteúdo e suspender a conta nesses casos, e colaborar com as autoridades quando a lei exigir.</p>
    </Section>
    <Section title="5. Notificações de violação">
      <p>Se você acredita que um conteúdo processado pelo ClipStudio viola os seus direitos, escreva para [E-MAIL DE CONTATO] com a identificação do conteúdo, dos direitos e um meio de contato. Analisaremos a notificação e poderemos remover o conteúdo.</p>
    </Section>
    <Section title="6. Planos, limites e guarda dos arquivos">
      <p>O plano gratuito tem limites de uso e pode incluir marca d&apos;água. Os planos pagos, preços e formas de pagamento são informados no site antes da contratação. Os vídeos e cortes ficam guardados pelo prazo informado no plano e depois são apagados automaticamente; baixe o que quiser guardar.</p>
    </Section>
    <Section title="7. Encerramento">
      <p>Você pode excluir a sua conta a qualquer momento em &quot;Minha conta&quot;. Podemos suspender ou encerrar contas que violem estes Termos. Após a exclusão, os seus projetos e arquivos são apagados, salvo o que a lei nos obrigar a guardar.</p>
    </Section>
    <Section title="8. Responsabilidade">
      <p>O serviço é oferecido como está. Na medida permitida pela lei, não respondemos por perdas decorrentes do uso dos cortes, de indisponibilidades temporárias ou de decisões tomadas com base nas sugestões automáticas. Nada nestes Termos limita direitos garantidos pelo Código de Defesa do Consumidor.</p>
    </Section>
    <Section title="9. Mudanças e foro">
      <p>Podemos atualizar estes Termos; mudanças relevantes serão avisadas por e-mail ou no site. Estes Termos seguem a lei brasileira, e fica eleito o foro de [CIDADE/UF], sem prejuízo do foro do domicílio do consumidor.</p>
    </Section>
  </LegalPage>;
}
