# Homologação

O objetivo é confirmar o novo servidor e o Raspberry antes de trocar a operação. Use um banco de teste e um perfil do tipo de estabelecimento que vai operar. Registre a mesa de teste e o pedido esperado.

## Servidor e login

| Verificação | Resultado esperado |
| --- | --- |
| Abrir a origem HTTPS | Certificado válido e tela de login |
| Senha incorreta | Mensagem genérica; sem acesso ao painel |
| Login correto | Painel administrativo |
| Sair e tentar acessar APIs administrativas | Acesso negado |
| Reiniciar o contêiner | Dados e usuário administrador preservados |
| Gerar e consumir um código de pareamento | Apenas um dispositivo recebe a credencial |
| Reutilizar código consumido/expirado | Pareamento negado |
| Revogar o dispositivo | Operações seguintes são negadas |

## Atendimento do totem

1. Crie um dispositivo de teste para uma mesa e pareie o Raspberry.
2. Confira a mesa fixa e a ausência de navegação administrativa.
3. Inicie pelo botão e permita o microfone no navegador.
4. Peça dois produtos reais do cardápio de teste, um com retirada permitida e outro com opção de preparo. Por exemplo, no perfil de cafeteria peça uma tapioca sem tomate e um café descafeinado.
5. Corrija uma quantidade e recuse um complemento; confira a transcrição e o resumo.
6. Antes da confirmação, verifique que não existe pedido recebido pela cozinha.
7. Confirme em uma fala posterior à revisão e confira um único pedido no Kanban.
8. Avance recebido → em preparo → pronto → entregue e consulte o andamento no atendimento a cada etapa.
9. Confira a despedida completa e o retorno pelo botão.

## Chamados humanos

| Ação | Resultado esperado |
| --- | --- |
| Pedir um garçom, sem informar nome | Chamado criado imediatamente |
| Consultar pedido | Não cria nem reforça chamado humano |
| Aguardar 2 minutos | Atenção amarela com tempo desde o primeiro chamado |
| Aguardar 5 minutos | Alerta vermelho |
| Pedir novamente antes da conclusão | Mesmo cartão, contador maior, Urgente e prioridade |
| Reenviar a mesma requisição de rede | Não aumenta o contador |
| Concluir e chamar de novo | Novo cartão com contador inicial |

## Isolamento

Uma credencial de dispositivo deve ser recusada ao tentar acessar pedidos de outro atendimento, escolher outra mesa, listar pedidos globais ou alterar configurações administrativas. A chave permanente da OpenAI e a credencial de dispositivo não podem aparecer nos recursos estáticos ou nas respostas de configuração para o navegador.

## Equipamento

Teste em condições próximas à mesa do restaurante: distância do microfone, ruído, eco, brilho, tamanho das letras, internet e energia. Ouça a naturalidade da voz e confira a compreensão de nomes, quantidades, negações e correções. Testes automatizados não substituem essa avaliação física.

## Aprovação da troca

Registre servidor, domínio, commit, versão do pacote do Raspberry, mesas testadas, data e responsável. Só depois da aprovação decida se haverá importação de dados, troca de domínio ou desativação da instalação anterior. Nenhuma dessas ações é automática neste projeto.
