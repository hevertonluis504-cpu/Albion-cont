import discord
from discord import app_commands
from discord.ext import commands
from pymongo import MongoClient, ReturnDocument
from datetime import datetime, timezone
from http.server import HTTPServer, BaseHTTPRequestHandler
import re
import threading
import os

TOKEN = os.getenv("DISCORD_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
DB_NAME = os.getenv("MONGO_DB_NAME", "albion_bot")
PORT = int(os.getenv("PORT", 10000))

# --- BANCO DE DADOS (MONGODB) ---
mongo_client = MongoClient(MONGO_URI)
db = mongo_client[DB_NAME]

col_templates = db["templates"]
col_events = db["events"]
col_points = db["season_points"]
col_config = db["guild_config"]

# Regex para emojis customizados do Discord: <:nome:id> ou <a:nome:id>
CUSTOM_EMOJI_RE = re.compile(r"(<a?:[a-zA-Z0-9_]+:\d+>)")


def _separar_emoji_e_texto(texto: str):
    match = CUSTOM_EMOJI_RE.search(texto)
    if match:
        emoji_str = match.group(1)
        label = texto.replace(emoji_str, "").strip()
        return emoji_str, label or "Role"
    return None, texto.strip()


# --- SERVIDOR HTTP SIMPLES PARA O RENDER ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot Albion online!")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        return
        


def start_health_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    server.serve_forever()


class BotAlbion(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await self.tree.sync()

        for doc in col_events.find({"aberta": True}):
            view = PartyView.from_doc(doc)
            self.add_view(view, message_id=doc["_id"])


bot = BotAlbion()


# --- MODAL PARA ALTERAR QUANTIDADE DE VAGAS ---
class QtdPlayersModal(discord.ui.Modal, title="Alterar Quantidade de Players"):
    nova_qtd = discord.ui.TextInput(
        label="Nova quantidade máxima",
        placeholder="Ex: 5, 7, 10, 20...",
        max_length=3,
    )

    def __init__(self, party_view: "PartyView"):
        super().__init__()
        self.party_view = party_view

    async def on_submit(self, interaction: discord.Interaction):
        if not self.nova_qtd.value.isdigit() or int(self.nova_qtd.value) < 1:
            await interaction.response.send_message(
                "Digite um número válido maior que 0.", ephemeral=True
            )
            return

        nova_max = int(self.nova_qtd.value)
        if nova_max < self.party_view.total_players():
            await interaction.response.send_message(
                f"Já existem {self.party_view.total_players()} players na PT. Remova alguém antes de diminuir.",
                ephemeral=True,
            )
            return

        self.party_view.max_players = nova_max
        self.party_view.save_to_db()
        await interaction.response.edit_message(
            embed=self.party_view.gerar_embed(), view=self.party_view
        )


# --- VIEW PERSISTENTE DA PT ---
class PartyView(discord.ui.View):
    def __init__(
        self,
        message_id: int | None,
        guild_id: int,
        channel_id: int,
        organizer_id: int,
        titulo: str,
        descricao: str,
        cidade: str,
        build: str,
        horario: str,
        roles_map: dict[str, list[int]],
        max_players: int,
        pontos: int = 1,
        aberta: bool = True,
        created_at: str | None = None,
    ):
        super().__init__(timeout=None)
        self.message_id = message_id
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.organizer_id = organizer_id
        self.titulo = titulo
        self.descricao = descricao
        self.cidade = cidade
        self.build = build
        self.horario = horario
        self.roles_map = {k: list(v) for k, v in roles_map.items()}
        self.max_players = max_players
        self.pontos = pontos
        self.aberta = aberta
        self.created_at = created_at or datetime.now(timezone.utc).isoformat()
        self._criar_botoes()

    @classmethod
    def from_doc(cls, doc: dict) -> "PartyView":
        return cls(
            message_id=doc["_id"],
            guild_id=doc["guild_id"],
            channel_id=doc["channel_id"],
            organizer_id=doc["organizer_id"],
            titulo=doc["titulo"],
            descricao=doc["descricao"],
            cidade=doc["cidade"],
            build=doc["build"],
            horario=doc["horario"],
            roles_map=doc["roles_map"],
            max_players=doc["max_players"],
            pontos=doc.get("pontos", 1),
            aberta=doc.get("aberta", True),
            created_at=doc.get("created_at"),
        )

    def save_to_db(self):
        if not self.message_id:
            return
        col_events.update_one(
            {"_id": self.message_id},
            {
                "$set": {
                    "guild_id": self.guild_id,
                    "channel_id": self.channel_id,
                    "organizer_id": self.organizer_id,
                    "titulo": self.titulo,
                    "descricao": self.descricao,
                    "cidade": self.cidade,
                    "build": self.build,
                    "horario": self.horario,
                    "roles_map": self.roles_map,
                    "max_players": self.max_players,
                    "pontos": self.pontos,
                    "aberta": self.aberta,
                    "created_at": self.created_at,
                }
            },
            upsert=True,
        )

    def _criar_botoes(self):
        self.clear_items()
        if not self.aberta:
            return

        for idx, role in enumerate(list(self.roles_map.keys())[:20]):
            emoji_obj, label_txt = _separar_emoji_e_texto(role)
            btn = discord.ui.Button(
                label=label_txt[:80],
                emoji=emoji_obj,
                style=discord.ButtonStyle.secondary,
                custom_id=f"albion_role_{self.message_id or 0}_{idx}",
            )
            btn.callback = self._fazer_callback_role(role)
            self.add_item(btn)

        btn_qtd = discord.ui.Button(
            label="Qtd. Players",
            emoji="🔢",
            style=discord.ButtonStyle.primary,
            row=4,
            custom_id=f"albion_qtd_{self.message_id or 0}",
        )
        btn_qtd.callback = self.alterar_qtd
        self.add_item(btn_qtd)

        btn_fechar = discord.ui.Button(
            label="Encerrar Ping",
            emoji="🔒",
            style=discord.ButtonStyle.danger,
            row=4,
            custom_id=f"albion_close_{self.message_id or 0}",
        )
        btn_fechar.callback = self.encerrar_ping
        self.add_item(btn_fechar)

    def total_players(self) -> int:
        return sum(len(lista) for lista in self.roles_map.values())

    def _fazer_callback_role(self, role_name: str):
        async def callback(interaction: discord.Interaction):
            if not self.aberta:
                await interaction.response.send_message(
                    "Este ping já foi encerrado.", ephemeral=True
                )
                return

            user_id = interaction.user.id

            if user_id in self.roles_map[role_name]:
                self.roles_map[role_name].remove(user_id)
                self.save_to_db()
                await interaction.response.edit_message(
                    embed=self.gerar_embed(), view=self
                )
                return

            ja_na_pt = False
            for r in self.roles_map:
                if user_id in self.roles_map[r]:
                    self.roles_map[r].remove(user_id)
                    ja_na_pt = True

            if not ja_na_pt and self.total_players() >= self.max_players:
                await interaction.response.send_message(
                    "A PT já está cheia!", ephemeral=True
                )
                return

            self.roles_map[role_name].append(user_id)
            self.save_to_db()
            await interaction.response.edit_message(
                embed=self.gerar_embed(), view=self
            )

        return callback

    async def alterar_qtd(self, interaction: discord.Interaction):
        if (
            interaction.user.id != self.organizer_id
            and not interaction.user.guild_permissions.manage_messages
        ):
            await interaction.response.send_message(
                "Apenas o organizador pode alterar a quantidade de vagas.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(QtdPlayersModal(self))

    async def encerrar_ping(self, interaction: discord.Interaction):
        if (
            interaction.user.id != self.organizer_id
            and not interaction.user.guild_permissions.manage_messages
        ):
            await interaction.response.send_message(
                "Apenas o organizador pode encerrar o ping.", ephemeral=True
            )
            return

        self.aberta = False
        participantes = {
            uid for lista in self.roles_map.values() for uid in lista
        }

        col_events.update_one(
            {"_id": self.message_id}, {"$set": {"aberta": False}}
        )
        for uid in participantes:
            col_points.update_one(
                {"guild_id": self.guild_id, "user_id": uid},
                {
                    "$inc": {
                        "pontos": self.pontos,
                        "eventos_concluidos": 1,
                    }
                },
                upsert=True,
            )

        self._criar_botoes()
        await interaction.response.edit_message(embed=self.gerar_embed(), view=None)
        if participantes:
            await interaction.followup.send(
                f"🏆 Conteúdo encerrado! **+{self.pontos} ponto(s)** computados para {len(participantes)} participante(s)."
            )

    def gerar_embed(self) -> discord.Embed:
        cor = discord.Color.green() if self.aberta else discord.Color.red()
        status_txt = "🟢 Aberta" if self.aberta else "🔴 Encerrada"

        embed = discord.Embed(
            title=f"⚔️ {self.titulo} • {self.total_players()}/{self.max_players}",
            description=f"*{self.descricao}*\n{'—' * 22}",
            color=cor,
        )
        embed.add_field(
            name="",
            value=f"**Status:** {status_txt}\n**Organizador:** <@{self.organizer_id}>",
            inline=False,
        )
        embed.add_field(name="📍 Saída", value=f"`{self.cidade}`", inline=False)
        embed.add_field(name="🛡️ Build", value=f"`{self.build}`", inline=False)
        embed.add_field(name="🕒 Horário", value=f"`{self.horario}`", inline=False)

        linhas_pt = []
        for role, users in self.roles_map.items():
            if not users:
                linhas_pt.append(f"• **{role}:** `Vago`")
            else:
                mencoes = ", ".join(f"<@{u}>" for u in users)
                linhas_pt.append(f"• **{role}:** {mencoes}")

        embed.add_field(
            name="👥 Formação da PT", value="\n".join(linhas_pt), inline=False
        )
        embed.set_footer(
            text=f"Temporada Albion • +{self.pontos} ponto(s) ao encerrar o conteúdo"
        )
        return embed


def get_ping_channel(guild_id: int) -> int | None:
    doc = col_config.find_one({"_id": guild_id})
    return doc.get("ping_channel_id") if doc else None


async def publicar_evento(
    interaction: discord.Interaction,
    titulo: str,
    descricao: str,
    cidade: str,
    build: str,
    horario: str,
    roles: list[str],
    max_players: int,
    pontos: int,
):
    ping_channel_id = get_ping_channel(interaction.guild_id)
    target_channel = interaction.channel

    if ping_channel_id and interaction.channel_id != ping_channel_id:
        canal = interaction.guild.get_channel(ping_channel_id)
        if canal:
            target_channel = canal

    roles_map = {r: [] for r in roles}
    view = PartyView(
        message_id=None,
        guild_id=interaction.guild_id,
        channel_id=target_channel.id,
        organizer_id=interaction.user.id,
        titulo=titulo,
        descricao=descricao,
        cidade=cidade,
        build=build,
        horario=horario,
        roles_map=roles_map,
        max_players=max_players,
        pontos=pontos,
    )

    if target_channel.id == interaction.channel_id:
        await interaction.response.send_message(
            content="@everyone",
            embed=view.gerar_embed(),
            view=view,
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )
        msg = await interaction.original_response()
    else:
        msg = await target_channel.send(
            content="@everyone",
            embed=view.gerar_embed(),
            view=view,
            allowed_mentions=discord.AllowedMentions(everyone=True),
        )
        await interaction.response.send_message(
            f"✅ Ping enviado no canal {target_channel.mention}!",
            ephemeral=True,
        )

    view.message_id = msg.id
    view._criar_botoes()
    view.save_to_db()
    await msg.edit(embed=view.gerar_embed(), view=view)
    bot.add_view(view, message_id=msg.id)


# --- CONFIGURAÇÃO DE CANAL (ADMIN) ---
@bot.tree.command(
    name="configurar-canal",
    description="Define o canal oficial para onde os pings serão enviados",
)
@app_commands.default_permissions(administrator=True)
@app_commands.describe(canal="Canal onde os pings de conteúdo serão postados")
async def configurar_canal(
    interaction: discord.Interaction, canal: discord.TextChannel
):
    col_config.update_one(
        {"_id": interaction.guild_id},
        {"$set": {"ping_channel_id": canal.id}},
        upsert=True,
    )
    await interaction.response.send_message(
        f"✅ Canal oficial de pings definido para {canal.mention}.",
        ephemeral=True,
    )


# --- RESETAR TEMPORADA (ADMIN) ---
@bot.tree.command(
    name="reset-temporada",
    description="Zera todos os pontos de temporada da guilda (apenas Admins)",
)
@app_commands.default_permissions(administrator=True)
async def reset_temporada(interaction: discord.Interaction):
    res = col_points.delete_many({"guild_id": interaction.guild_id})
    await interaction.response.send_message(
        f"♻️ Temporada resetada! **{res.deleted_count}** registro(s) de pontuação foram zerados.",
        ephemeral=True,
    )


# --- REMOVER PONTOS DE UM JOGADOR (ADMIN) ---
@bot.tree.command(
    name="remover-pontos",
    description="Remove pontos de temporada de um jogador específico (apenas Admins)",
)
@app_commands.default_permissions(administrator=True)
@app_commands.describe(
    jogador="Membro do qual você quer remover pontos",
    quantidade="Quantidade de pontos a remover",
)
async def remover_pontos(
    interaction: discord.Interaction,
    jogador: discord.Member,
    quantidade: int,
):
    if quantidade <= 0:
        await interaction.response.send_message(
            "A quantidade precisa ser maior que 0.", ephemeral=True
        )
        return

    doc = col_points.find_one(
        {"guild_id": interaction.guild_id, "user_id": jogador.id}
    )
    if not doc or doc.get("pontos", 0) <= 0:
        await interaction.response.send_message(
            f"{jogador.mention} não tem pontos registrados nesta temporada.",
            ephemeral=True,
        )
        return

    pontos_atuais = doc.get("pontos", 0)
    novos_pontos = max(0, pontos_atuais - quantidade)

    col_points.update_one(
        {"guild_id": interaction.guild_id, "user_id": jogador.id},
        {"$set": {"pontos": novos_pontos}},
    )

    await interaction.response.send_message(
        f"✅ Removidos **{pontos_atuais - novos_pontos} ponto(s)** de {jogador.mention}. "
        f"Saldo atual: **{novos_pontos} pts**.",
        ephemeral=True,
    )


# --- ADICIONAR PONTOS A UM JOGADOR (ADMIN) ---
@bot.tree.command(
    name="adicionar-pontos",
    description="Adiciona pontos de temporada a um jogador específico (apenas Admins)",
)
@app_commands.default_permissions(administrator=True)
@app_commands.describe(
    jogador="Membro que vai receber os pontos",
    quantidade="Quantidade de pontos a adicionar",
)
async def adicionar_pontos(
    interaction: discord.Interaction,
    jogador: discord.Member,
    quantidade: int,
):
    if quantidade <= 0:
        await interaction.response.send_message(
            "A quantidade precisa ser maior que 0.", ephemeral=True
        )
        return

    doc = col_points.find_one_and_update(
        {"guild_id": interaction.guild_id, "user_id": jogador.id},
        {"$inc": {"pontos": quantidade}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )

    await interaction.response.send_message(
        f"✅ Adicionados **{quantidade} ponto(s)** para {jogador.mention}. "
        f"Saldo atual: **{doc['pontos']} pts**.",
        ephemeral=True,
    )


# --- TEMPLATES ---
@bot.tree.command(
    name="criar-template",
    description="Salva um novo template de conteúdo para Albion Online",
)
@app_commands.describe(
    nome="Nome curto (ex: dg-grupo)",
    titulo="Título no topo do card (ex: DG de Grupo)",
    roles="Cargos separados por vírgula (ex: <:tank:123> Tank, <:healer:456> Healer)",
    build_padrao="Build/Tier padrão (ex: T7, 1300 IP)",
    qtd_players="Quantidade padrão de vagas",
    pontos="Pontos de temporada ao encerrar (padrão: 1)",
)
async def criar_template(
    interaction: discord.Interaction,
    nome: str,
    titulo: str,
    roles: str,
    build_padrao: str = "T7",
    qtd_players: int = 5,
    pontos: int = 1,
):
    lista_roles = [r.strip() for r in roles.split(",") if r.strip()]
    if not lista_roles:
        await interaction.response.send_message(
            "Informe pelo menos uma role separada por vírgula.", ephemeral=True
        )
        return

    chave = nome.lower().strip()
    col_templates.update_one(
        {"guild_id": interaction.guild_id, "nome": chave},
        {
            "$set": {
                "titulo": titulo,
                "roles": lista_roles,
                "build": build_padrao,
                "max_players": qtd_players,
                "pontos": max(0, pontos),
            }
        },
        upsert=True,
    )

    await interaction.response.send_message(
        f"✅ Template **`{chave}`** salvo!\n"
        f"• **Título:** {titulo}\n"
        f"• **Vagas:** {qtd_players} | **Pontos:** +{pontos}\n"
        f"• **Build padrão:** {build_padrao}\n"
        f"• **Roles:** {', '.join(lista_roles)}",
        ephemeral=True,
    )


async def template_autocomplete(interaction: discord.Interaction, current: str):
    docs = col_templates.find({"guild_id": interaction.guild_id})
    return [
        app_commands.Choice(name=f"{d['titulo']} ({d['nome']})", value=d["nome"])
        for d in docs
        if current.lower() in d["nome"].lower()
        or current.lower() in d["titulo"].lower()
    ][:25]


@bot.tree.command(
    name="abrir", description="Abre um ping de conteúdo usando um template salvo"
)
@app_commands.autocomplete(template=template_autocomplete)
@app_commands.describe(
    template="Escolha o template salvo",
    cidade="Cidade ou portal de saída",
    horario="Data e horário (ex: Hoje 21:00, Assim que fechar a PT)",
    descricao="Descrição ou aviso extra",
    build="Opcional: sobrescreve a build padrão",
)
async def abrir(
    interaction: discord.Interaction,
    template: str,
    cidade: str,
    horario: str,
    descricao: str = "Hora de formar o grupo e partir!",
    build: str | None = None,
):
    chave = template.lower().strip()
    doc = col_templates.find_one(
        {"guild_id": interaction.guild_id, "nome": chave}
    )
    if not doc:
        await interaction.response.send_message(
            f"Template `{template}` não encontrado.", ephemeral=True
        )
        return

    await publicar_evento(
        interaction=interaction,
        titulo=doc["titulo"],
        descricao=descricao,
        cidade=cidade,
        build=build if build else doc["build"],
        horario=horario,
        roles=doc["roles"],
        max_players=doc["max_players"],
        pontos=doc.get("pontos", 1),
    )


# --- EVENTO PERSONALIZADO ---
@bot.tree.command(
    name="evento-personalizado",
    description="Cria um evento na hora sem precisar salvar template",
)
@app_commands.describe(
    titulo="Título do evento (ex: Roaming AVA)",
    roles="Cargos separados por vírgula (ex: <:tank:123> Tank, <:healer:456> Healer)",
    cidade="Cidade ou portal de saída",
    build="Build/Tier exigido (ex: T8 / 1400 IP)",
    horario="Data e horário",
    qtd_players="Quantidade máxima de vagas",
    descricao="Descrição do conteúdo",
    pontos="Pontos de temporada ao encerrar (padrão: 1)",
)
async def evento_personalizado(
    interaction: discord.Interaction,
    titulo: str,
    roles: str,
    cidade: str,
    build: str,
    horario: str,
    qtd_players: int = 10,
    descricao: str = "Evento personalizado aberto!",
    pontos: int = 1,
):
    lista_roles = [r.strip() for r in roles.split(",") if r.strip()]
    if not lista_roles:
        await interaction.response.send_message(
            "Informe pelo menos uma role separada por vírgula.", ephemeral=True
        )
        return

    await publicar_evento(
        interaction=interaction,
        titulo=titulo,
        descricao=descricao,
        cidade=cidade,
        build=build,
        horario=horario,
        roles=lista_roles,
        max_players=qtd_players,
        pontos=max(0, pontos),
    )


@bot.tree.command(name="templates", description="Lista os templates salvos")
async def listar_templates(interaction: discord.Interaction):
    docs = list(col_templates.find({"guild_id": interaction.guild_id}))
    if not docs:
        await interaction.response.send_message(
            "Nenhum template salvo ainda.", ephemeral=True
        )
        return
    linhas = [
        f"• **`{d['nome']}`** — {d['titulo']} ({d['max_players']} vagas, +{d.get('pontos', 1)} pts)"
        for d in docs
    ]
    await interaction.response.send_message("\n".join(linhas), ephemeral=True)


@bot.tree.command(name="remover-template", description="Remove um template salvo")
@app_commands.autocomplete(nome=template_autocomplete)
async def remover_template(interaction: discord.Interaction, nome: str):
    chave = nome.lower().strip()
    res = col_templates.delete_one(
        {"guild_id": interaction.guild_id, "nome": chave}
    )
    if res.deleted_count == 0:
        await interaction.response.send_message(
            f"Template `{chave}` não encontrado.", ephemeral=True
        )
        return
    await interaction.response.send_message(
        f"🗑️ Template **`{chave}`** removido.", ephemeral=True
    )


@bot.tree.command(
    name="ranking", description="Mostra o ranking de pontos de temporada da guilda"
)
async def ranking(interaction: discord.Interaction):
    docs = list(
        col_points.find({"guild_id": interaction.guild_id})
        .sort([("pontos", -1), ("eventos_concluidos", -1)])
        .limit(10)
    )
    if not docs:
        await interaction.response.send_message(
            "Ainda não há pontos registrados nesta temporada.", ephemeral=True
        )
        return

    medalhas = ["🥇", "🥈", "🥉"]
    linhas = []
    for i, d in enumerate(docs):
        prefixo = medalhas[i] if i < 3 else f"**{i + 1}.**"
        linhas.append(
            f"{prefixo} <@{d['user_id']}> — **{d['pontos']} pts** ({d['eventos_concluidos']} eventos)"
        )

    embed = discord.Embed(
        title="🏆 Ranking da Temporada • Albion Online",
        description="\n".join(linhas),
        color=discord.Color.gold(),
    )
    await interaction.response.send_message(embed=embed)


if __name__ == "__main__":
    if not TOKEN or not MONGO_URI:
        raise ValueError("Defina as variáveis DISCORD_TOKEN e MONGO_URI no Render.")
    threading.Thread(target=start_health_server, daemon=True).start()
    bot.run(TOKEN)
