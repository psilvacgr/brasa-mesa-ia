# Validação da edição Linux

Verificações executadas no ambiente de desenvolvimento:

| Verificação | Resultado |
| --- | --- |
| Backend central, regras existentes, cliente Raspberry, instaladores e restauração | 343 testes Python aprovados |
| Cliente de voz, prioridades e atualização do Kanban | 36 testes JavaScript aprovados |
| TypeScript e compilação da interface | Aprovados |
| Instalação npm e build em cópia limpa, sem dependências do checkout anterior | Aprovados |
| Compilação e seleção dos arquivos do cliente Raspberry | Aprovadas |
| Varredura de padrões de credenciais e exclusão de dados de execução | Aprovada nos arquivos selecionados |
| Integração servidor ↔ cliente Raspberry | Aprovada em HTTP/ASGI isolado, com banco temporário |
| Origem HTTPS com IPv4 e porta 8443 | Login, cookie seguro e rejeição de Host/Origin divergentes aprovados em ASGI |
| Gerenciador GitHub do servidor | 57 testes incluídos no total Python; adoção, backup offline, rollback, rede e recuperação após crash |
| Cliente Raspberry e atualizador | 108 testes incluídos no total Python; pacote real produtor/consumidor, integridade, quietude e reversão |
| Heartbeat e revisão de implantação | Atividade real, polling inerte e sanitização da revisão aprovados em ASGI |

Os testes incluem senha e sessão administrativa, origem das requisições, pareamento único e temporário, credenciais individuais, isolamento de mesa e sessão, revogação, pedidos, andamento do Kanban, reforço e prioridade dos chamados e transcrição parcial sem autorizar pedido.

O backend Python concentra os testes de configuração da OpenAI. Os testes JavaScript desta edição concentram-se no cliente de voz do navegador, pois a API TypeScript específica da hospedagem anterior não faz parte desta implantação.

O `package-lock.json` foi regenerado a partir de apenas `package.json`, em diretório vazio. A validação usou outra cópia isolada contendo somente os fontes necessários ao build: `npm ci --include=dev` e `npm run build` concluíram com Node.js 24.22.1 e npm 11.9.0. A verificação de lançamento também rejeita locks que apontem para diretórios locais. O lock contém 103 entradas de pacotes e não contém dependências `link`, caminhos `file:` ou referências ao checkout do Site. Nenhum symlink da instalação limpa aponta para fora do seu próprio `node_modules`.

Limites desta validação:

- O instalador PowerShell foi revisado estaticamente; não foi executado em Windows neste ambiente. A instalação e os timers systemd também precisam ser executados nos equipamentos reais.
- Não há Docker disponível neste ambiente. O operador apresentou a saída de construção bem-sucedida da imagem no servidor de destino; a execução e o acesso público continuam em homologação.
- A configuração Caddy para IP foi conferida contra a documentação oficial e o YAML foi validado. A validação pelo binário Caddy, a emissão e a renovação do certificado precisam ser confirmadas no servidor de destino.
- A inspeção visual da nova tela de login ficou pendente porque o serviço de preview não conseguiu localizar o executável do Vite, apesar de a compilação pela linha de comando ter passado.
- Não foram executadas chamadas pagas à OpenAI nesta edição, nem gravado áudio real.
- Instalação no servidor de destino, DNS, certificado HTTPS, reinício automático, microfone, saída de áudio e botão físico ainda precisam seguir o roteiro de homologação.

Nesta versão, o instalador principal usa GitHub privado e HTTPS por IP; DNS não é necessário para esse modo. A revisão incluiu pin oficial do host GitHub, isolamento da deploy key no servidor, pacotes sem segredos e testes de recuperação antes/depois da abertura do tráfego. Os testes são locais e simulados onde dependem de Docker, SSH e systemd, e não constituem confirmação de ativação no servidor.

O Site original no ChatGPT permanece publicado, com banco independente. Nenhum processo deste pacote o desativa ou migra seus dados automaticamente.
