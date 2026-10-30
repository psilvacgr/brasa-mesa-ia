# Validação da edição Linux

Verificações executadas no ambiente de desenvolvimento:

| Verificação | Resultado |
| --- | --- |
| Backend central, regras existentes, cliente Raspberry e restauração | 211 testes Python aprovados |
| Cliente de voz, prioridades e atualização do Kanban | 36 testes JavaScript aprovados |
| TypeScript e compilação da interface | Aprovados |
| Compilação e seleção dos arquivos do cliente Raspberry | Aprovadas |
| Varredura de padrões de credenciais e exclusão de dados de execução | Aprovada nos arquivos selecionados |
| Integração servidor ↔ cliente Raspberry | Aprovada em HTTP/ASGI isolado, com banco temporário |

Os testes incluem senha e sessão administrativa, origem das requisições, pareamento único e temporário, credenciais individuais, isolamento de mesa e sessão, revogação, pedidos, andamento do Kanban, reforço e prioridade dos chamados e transcrição parcial sem autorizar pedido.

O backend Python concentra os testes de configuração da OpenAI. Os testes JavaScript desta edição concentram-se no cliente de voz do navegador, pois a API TypeScript específica da hospedagem anterior não faz parte desta implantação.

Limites desta validação:

- A imagem Docker não foi executada: não há Docker disponível neste ambiente.
- A inspeção visual da nova tela de login ficou pendente porque o serviço de preview não conseguiu localizar o executável do Vite, apesar de a compilação pela linha de comando ter passado.
- Não foram executadas chamadas pagas à OpenAI nesta edição, nem gravado áudio real.
- Instalação no servidor de destino, DNS, certificado HTTPS, reinício automático, microfone, saída de áudio e botão físico ainda precisam seguir o roteiro de homologação.

O Site original no ChatGPT permanece publicado, com banco independente. Nenhum processo deste pacote o desativa ou migra seus dados automaticamente.
