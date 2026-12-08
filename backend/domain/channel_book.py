"""Register console sockets and their independent gain and latency ceilings."""
from typing import Annotated
from pydantic import BaseModel,Field,StringConstraints
from core.errors import DomainError

Ref=Annotated[str,StringConstraints(strip_whitespace=True,pattern=r"^[A-Z0-9-]{3,34}$")]


class Broadcast(BaseModel):
    code:Ref
    title:str=Field(min_length=3,max_length=96)


class Channel(BaseModel):
    code:Ref
    socket_ref:Ref
    max_gain_db:float=Field(ge=0,le=20)
    max_delay_ms:float=Field(ge=5,le=2000)


def broadcast(conn,code):
    row=conn.execute("SELECT * FROM broadcasts WHERE code=%s",(code,)).fetchone()
    if not row:
        raise DomainError(404,"Broadcast run not found")
    return row


def channel(conn,show,code,*,lock=False):
    sql="SELECT * FROM mixer_inputs WHERE broadcast_code=%s AND code=%s"
    row=conn.execute(sql+(" FOR UPDATE" if lock else ""),(show,code)).fetchone()
    if not row:
        raise DomainError(404,"Mixer socket not found")
    return row


def add_broadcast(conn,body):
    return conn.execute("INSERT INTO broadcasts VALUES (%s,%s) RETURNING *",(body.code,body.title)).fetchone()


def add_channel(conn,show,body):
    broadcast(conn,show)
    row=conn.execute("INSERT INTO mixer_inputs VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (show,body.code,body.socket_ref,body.max_gain_db,body.max_delay_ms)).fetchone()
    # 通道名之外，实物插口同时入台账，供换修单做旧/新插口身份与配额留痕。
    conn.execute("INSERT INTO physical_sockets(socket_ref,broadcast_code,rated_gain_db,"
                 "rated_delay_ms,state) VALUES (%s,%s,%s,%s,'active') "
                 "ON CONFLICT (socket_ref) DO NOTHING",
                 (body.socket_ref,show,body.max_gain_db,body.max_delay_ms))
    return row
