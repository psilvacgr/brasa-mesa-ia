# Arquitetura

## Distribuição de versões

O gerenciador do servidor busca a branch `main` do repositório privado com uma chave SSH somente de leitura, exclusiva deste servidor. Cada commit completo gera um checkout e uma imagem identificados pela revisão. O arquivo de ambiente, os snapshots e o banco persistente permanecem fora dos checkouts. A atualização fecha o proxy para validar a candidata e restaura o snapshot anterior somente enquanto nenhum tráfego tiver sido reaberto; após reabrir o proxy, uma falha de verificação HTTPS é reportada sem substituir pedidos novos por um banco antigo.

O Raspberry recebe um manifesto e um ZIP somente do cliente por `/api/client-update/manifest` e `/api/client-update/package`, usando a identidade já pareada. Esses endpoints exigem autenticação e respeitam a revogação do dispositivo. O cliente verifica TLS, hash, tamanho e caminhos do pacote, prepara uma versão separada e mantém o pareamento fora dela. Nenhuma chave GitHub ou OpenAI é distribuída com o cliente. Heartbeats durante uma conversa ativa permitem adiar atualizações; as consultas periódicas de status não são contadas como atendimento.

## Fluxo de atendimento

O servidor Linux centraliza o cardápio, os pedidos e os chamados. Os computadores da cozinha e do salão abrem o site por HTTPS e usam login administrativo. Cada totem abre sua interface local no Chromium; um serviço no Raspberry encaminha as operações permitidas ao servidor.

O cliente local também lê o botão GPIO e envia seu evento ao navegador. A permissão do microfone é solicitada pelo navegador. A conexão de áudio WebRTC usa uma credencial efêmera obtida no servidor; a chave permanente da OpenAI nunca é enviada ao totem.

| Ligação | Meio | Autenticação |
| --- | --- | --- |
| Equipe → site | HTTPS | Usuário, senha e cookie de sessão |
| Navegador do totem → serviço local | HTTP em loopback | Origem/Host local verificados |
| Serviço do totem → servidor | HTTPS com validação de certificado | Credencial exclusiva do dispositivo |
| Navegador do totem → OpenAI | WebRTC | Credencial efêmera com prazo curto |
| Botão → serviço local | GPIO | Evento físico local, com filtro de repique |

## Dados

O SQLite do servidor guarda produtos, configurações, atendimentos, pedidos, chamados e os registros necessários à autenticação. O volume Docker `brasa_data` persiste em atualizações e reinícios. O arquivo é `/data/mesa.sqlite3` dentro do contêiner.

Os pedidos pertencem a um atendimento. Um dispositivo pode consultar e alterar apenas seus atendimentos e sua mesa cadastrada. Trocar o número da mesa na URL ou informar o identificador de outro atendimento não concede acesso a dados alheios.

Chamados repetidos reutilizam o cartão ainda ativo. O contador e o horário do último reforço são atualizados; o horário inicial permanece. Uma chave de idempotência evita contar o mesmo reenvio de rede como nova solicitação. Concluir o chamado encerra seus alertas; um novo pedido de ajuda inicia outro cartão.

## Autenticação

O administrador é criado por um comando local no servidor e define sua senha de forma interativa. O banco guarda o hash da senha, não a senha em texto. A sessão web usa um identificador aleatório em cookie `HttpOnly`, com `Secure` em produção e política de mesma origem. O servidor valida autorização em cada operação.

O pareamento exige um código temporário, gerado pelo administrador. Seu uso produz uma identidade exclusiva para o dispositivo. A credencial final é configurada depois da instalação, não faz parte do pacote e não é devolvida ao JavaScript da página. O servidor guarda o verificador necessário à autenticação e permite revogar o dispositivo.

Endpoints administrativos, como listas globais da cozinha, chamados, alterações do cardápio e pareamento, não são permitidos para credenciais de dispositivo. A interface do Raspberry também oculta essas opções, mas o bloqueio efetivo é feito no servidor.

## Limites desta implantação

- Um servidor e um processo Uvicorn atendem a demonstração. Não execute réplicas independentes com cópias do banco, pois os pedidos ficariam separados.
- O áudio exige internet. O cliente não executa um modelo de IA local nem recebe a chave da OpenAI.
- O novo servidor e o Site hospedado no ChatGPT têm bancos separados. Não foi implementada sincronização ou migração automática do D1.
- GPIO, orientação da tela, eco e volume precisam de verificação no Raspberry real.

## Estrutura do código

| Diretório | Conteúdo |
| --- | --- |
| `app`, `web`, `public` | Interface React e recursos visuais |
| `lib/mesa` | Cliente de voz, regras de interface e definições canônicas do cardápio/Bia |
| `server` | API Linux, regras de negócio e autenticação |
| `raspberry` | Cliente local do totem e serviço GPIO |
| `deploy` | Configuração de proxy, verificação de saúde e rotinas operacionais |
| `docs` | Instalação, arquitetura e homologação |

Definições compartilhadas devem ser mantidas alinhadas pelo processo de build. Dados operacionais e configurações preenchidas permanecem fora do código versionado.
