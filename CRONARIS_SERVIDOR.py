#!/usr/bin/env python3
"""Cronaris Conectado V1.14 – servidor privado LAN, sem dependências (Python 3.9+).

O mestre usa CRONARIS_MESTRE.html. Os jogadores abrem http://IP:8765/j/CONVITE.
Não exponha esta porta diretamente à internet: HTTP LAN não fornece criptografia.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'CRONARIS_DADOS'
DATA.mkdir(exist_ok=True)
STATE_PATH = DATA / 'estado.json'
MEDIA_DIR = DATA / 'midias'
MEDIA_DIR.mkdir(exist_ok=True)
PLAYER_HTML = ROOT / 'CRONARIS_JOGADOR.html'
MASTER_HTML = ROOT / 'CRONARIS_MESTRE.html'
LOCK = threading.RLock()
MAX_JSON = 36 * 1024 * 1024


def new_token(n=24):
    return secrets.token_urlsafe(n)


def initial():
    return {'master_key': new_token(), 'players': {}, 'actions': [], 'scene': None,
            'combatV113': {'key':'','characters':{}}, 'concentrationV113': {}, 'effectsV114': {},
            'removedTokensV119': {'mapId':'','characterIds':[]}, 'movementUsage': {'key':'','values':{}}, 'movementSpecial':{'mapId':'','characters':{}}, 'media': {}, 'activity': [], 'chats': [], 'chatMedia': {}, 'library': {'items': [], 'abilities': []}, 'revision': 0, 'created': int(time.time())}


def load():
    try:
        saved = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(saved.get('players'), dict) or not saved.get('master_key'):
            raise ValueError('estado incompleto')
        saved.setdefault('actions', [])
        saved.setdefault('media', {})
        saved.setdefault('activity', [])
        saved.setdefault('chats', [])
        saved.setdefault('chatMedia', {})
        saved.setdefault('library', {'items': [], 'abilities': []})
        for pp in saved['players'].values():
            pp.setdefault('characters', [pp.get('characterId')] if pp.get('characterId') else [])
            pp.setdefault('snapshots', {})
            if pp.get('characterId') and pp.get('snapshot'):
                pp['snapshots'][pp['characterId']] = pp['snapshot']
        saved.setdefault('scene', None)
        saved.setdefault('sharedExplored', {})
        saved.setdefault('movementUsage', {'key':'','values':{}})
        saved.setdefault('combatV113', {'key':'','characters':{}})
        saved.setdefault('concentrationV113', {})
        saved.setdefault('effectsV114', {})
        saved.setdefault('movementSpecial', {'mapId':'','characters':{}})
        saved.setdefault('removedTokensV119', {'mapId':'','characterIds':[]})
        saved.setdefault('revision', 0)
        for p in saved['players'].values():
            p.setdefault('receipts', [])
            p.setdefault('snapshot', None)
        return saved
    except FileNotFoundError:
        v = initial()
        STATE_PATH.write_text(json.dumps(v, ensure_ascii=False, indent=2), encoding='utf-8')
        return v
    except Exception as exc:
        raise RuntimeError(f'Não consegui ler {STATE_PATH}: {exc}. Faça uma cópia antes de corrigir.')


STATE = load()


def save():
    p = STATE_PATH.with_suffix('.tmp')
    with p.open('w', encoding='utf-8') as f:
        json.dump(STATE, f, ensure_ascii=False, separators=(',', ':'))
        f.flush()
        os.fsync(f.fileno())
    os.replace(p, STATE_PATH)


def fail(status, message):
    raise APIError(status, message)


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


def safe_text(value, length=120):
    return str(value or '').strip()[:length]



# V1.3 — cadastro especializado, validado no servidor antes de chegar à Mesa.
ABILITY_STATS=('Força','Destreza','Constituição','Inteligência','Sabedoria','Carisma','Nenhum')
ITEM_KINDS=('weapon','armor','shield','equipment','consumable','tool','item')
ABILITY_KINDS=('spell','technique','class','passive','ability')
def choice(raw, options, fallback):
    return raw if raw in options else fallback

def limited_number(raw, default=0, low=-1000, high=100000):
    try: return max(low,min(high,float(raw)))
    except (TypeError,ValueError,OverflowError): return default

def clean_dice(raw, limit=100):
    val=safe_text(raw,limit).strip()
    # Apenas expressões curtas e operadores básicos, sem código e sem HTML.
    if val and not re.fullmatch(r'[0-9dD+\-*/.(){}A-Za-zÀ-ÿ_ ]{1,100}',val):fail(422,'Expressão de dados inválida.')
    return val

def clean_damage_components(raw, default_dice='', default_type='Cortante'):
    if not isinstance(raw,list): raw=[]
    arr=[]
    for d in raw[:6]:
        if not isinstance(d,dict):continue
        dice=clean_dice(d.get('dice',''),80)
        if not dice:continue
        arr.append({'dice':dice,'type':safe_text(d.get('type') or 'Sem tipo',40),
            'addAbilityMod':bool(d.get('addAbilityMod',False))})
    if not arr and default_dice:
        arr=[{'dice':clean_dice(default_dice),'type':safe_text(default_type,40),'addAbilityMod':True}]
    return arr

def sanitize_item(c, owner='', old=None):
    if not isinstance(c,dict):fail(422,'Cadastro de item inválido.')
    name=safe_text(c.get('name'),120)
    if not name:fail(422,'Informe o nome do item.')
    typ=choice(c.get('type'),ITEM_KINDS,'item')
    old=old or {}
    out={**old,'name':name,'type':typ,'description':safe_text(c.get('description'),3000),
      'rarity':choice(c.get('rarity'),('Comum','Incomum','Raro','Super-raro','Épico','Lendário','Mítico','Artefato'),'Comum'),
      'requirements':safe_text(c.get('requirements'),600),'specialEffect':safe_text(c.get('specialEffect'),1400),
      'weight':limited_number(c.get('weight'),0,0,100000), 'value':limited_number(c.get('value'),0,0,10000000),
      'creatorPlayerId':old.get('creatorPlayerId') or owner, 'cronarisShared':True,
      'cronarisRulesV13':True}
    if typ=='weapon':
        components=clean_damage_components(c.get('damageComponents'),c.get('damageDice','1d6'),c.get('damageType','Cortante'))
        out.update(weaponType=safe_text(c.get('weaponType'),90),
          attackStyle=choice(c.get('attackStyle'),('melee','ranged','magic'),'melee'),
          attackAbility=choice(c.get('attackAbility'),ABILITY_STATS,'Força'),
          attackBonus=as_int(c.get('attackBonus'),0,-100,100),
          weaponProficiency=bool(c.get('weaponProficiency',True)),
          damageComponents=components,
          range=safe_text(c.get('range'),90), targets=as_int(c.get('targets'),1,1,20),
          properties=safe_text(c.get('properties'),500),
          # Campos clássicos mantidos para o motor da V10.3.
          damageDice=clean_dice(c.get('damageDice') or (components[0].get('dice') if components else '') or '1d6'),
          damageType=safe_text(c.get('damageType') or (components[0].get('type') if components else '') or 'Cortante',40))
    elif typ in ('armor','shield'):
        out.update(armorType=choice(c.get('armorType'),('light','medium','heavy','shield'), 'shield' if typ=='shield' else 'light'),
          armorClass=as_int(c.get('armorClass'),2 if typ=='shield' else 11,0,100),
          maxDexBonus=as_int(c.get('maxDexBonus'),2,-1,20),
          minStrength=as_int(c.get('minStrength'),0,0,50),
          stealthDisadvantage=bool(c.get('stealthDisadvantage',False)),
          requiresProficiency=bool(c.get('requiresProficiency',False)),
          armorBonus=as_int(c.get('armorBonus'),0,-100,100),
          bonusStat='Classe de Armadura' if as_int(c.get('armorBonus')) else '',
          bonusValue=as_int(c.get('armorBonus'),0,-100,100))
    elif typ=='consumable':
        out.update(effect=choice(c.get('effect'),('none','heal','damage','resource'),'none'),
          dice=clean_dice(c.get('dice'),100),resource=safe_text(c.get('resource'),100),
          charges=as_int(c.get('charges'),1,1,999),consumedOnUse=bool(c.get('consumedOnUse',True)))
    elif typ in ('equipment','tool'):
        out.update(toolType=safe_text(c.get('toolType'),100),
          bonusStat=safe_text(c.get('bonusStat'),90),bonusValue=as_int(c.get('bonusValue'),0,-100,100),
          toolProficiency=bool(c.get('toolProficiency',False)),uses=as_int(c.get('uses'),0,0,999))
    else:out.update(effect='none')
    return out

def sanitize_ability(c, owner='', old=None):
    if not isinstance(c,dict):fail(422,'Cadastro de habilidade inválido.')
    name=safe_text(c.get('name'),120)
    if not name:fail(422,'Informe o nome da habilidade.')
    kind=choice(c.get('kind'),ABILITY_KINDS,'ability')
    mode=choice(c.get('rulesMode'),('dnd','mana','resource','free'),'dnd' if kind=='spell' else 'free')
    if kind!='spell' and mode=='dnd':mode='resource'
    old=old or {}
    out={**old,'name':name,'kind':kind,'rulesMode':mode,
      'creatorPlayerId':old.get('creatorPlayerId') or owner,'cronarisShared':True,
      'description':safe_text(c.get('description'),3500),
      'dice':clean_dice(c.get('dice'),100),
      'effect':choice(c.get('effect'),('none','damage','heal','resource'),'none'),
      'damageType':safe_text(c.get('damageType'),50),
      'resource':safe_text(c.get('resource'),100) if mode in ('mana','resource') else '',
      'cost':clean_dice(c.get('cost') or '0',100) if mode in ('mana','resource') else '0',
      'uses':as_int(c.get('uses'),0,0,999),
      'recharge':choice(c.get('recharge'),('short','long','turn','manual','none'),'long'),
      'range':safe_text(c.get('range'),100),'area':safe_text(c.get('area'),100),
      'condition':safe_text(c.get('condition'),90),
      'duration':as_int(c.get('duration'),0,0,10000),
      'concentration':bool(c.get('concentration',False)),
      'castingTime':safe_text(c.get('castingTime'),80),
      'actionType':choice(c.get('actionType'),('action','bonus','reaction','passive','free'),'action'),
      'requirements':safe_text(c.get('requirements'),600),
      'saveAbility':choice(c.get('saveAbility'),ABILITY_STATS,'Nenhum'),
      'saveDC':as_int(c.get('saveDC'),0,0,99),
      'attackAbility':choice(c.get('attackAbility'),ABILITY_STATS,'Nenhum'),
      'spellLevel':as_int(c.get('spellLevel'),0,0,9),
      'school':safe_text(c.get('school'),80),'components':safe_text(c.get('components'),200)}
    if mode!='dnd':out['spellLevel']=0
    return out

# === Cronaris V1.4: visão dinâmica calculada no servidor ===
import math

def clean_vision_rules(raw):
    d = raw if isinstance(raw,dict) else {}
    mode = d.get('mode') if d.get('mode') in ('manual','dynamic') else 'manual'
    style = d.get('style') if d.get('style') in ('black','mist','twilight','sepia') else 'mist'
    scope = d.get('scope') if d.get('scope') in ('individual','shared') else 'shared'
    walls = []
    for w in (d.get('walls') or [])[:150]:
        if not isinstance(w,dict):continue
        walls.append({'id':safe_text(w.get('id'),60), 'kind': 'door' if w.get('kind')=='door' else 'wall',
          'closed':bool(w.get('closed',True)),
          'blocksVision':w.get('blocksVision') is not False, 'blocksMovement':w.get('blocksMovement') is not False,
          'x1':limited_number(w.get('x1'),0,0,100),'y1':limited_number(w.get('y1'),0,0,100),
          'x2':limited_number(w.get('x2'),0,0,100),'y2':limited_number(w.get('y2'),0,0,100)})
    lights=[]
    for l in (d.get('lights') or [])[:60]:
        if not isinstance(l,dict):continue
        lights.append({'id':safe_text(l.get('id'),60),'x':limited_number(l.get('x'),50,0,100),
          'y':limited_number(l.get('y'),50,0,100),'radius':limited_number(l.get('radius'),6,0,50)})
    return {'mode':mode,'style':style,'scope':scope,'sight':limited_number(d.get('sight'),8,1,50),
      'darkvision':bool(d.get('darkvision',True)),'fogOpacity':limited_number(d.get('fogOpacity'),92,0,100),
      'memoryOpacity':limited_number(d.get('memoryOpacity'),58,0,100),
      'walls':walls,'lights':lights}





def apply_object_obstacles(scene):
    """Gera a geometria de bloqueio dos objetos sem alterar o original do mestre."""
    if not isinstance(scene,dict):return
    rules=scene.get('visionRules') or {}
    walls=rules.setdefault('walls',[])
    width=max(1.,float(scene.get('artWidth') or 1000.))
    height=max(1.,float(scene.get('artHeight') or width*.65))
    grid=scene.get('grid') or {}
    count=max(2.,float(grid.get('cols') or 25.))
    for obj in (scene.get('objectColliders') or scene.get('objects') or [])[:200]:
        if not isinstance(obj,dict):continue
        col=obj.get('collision') or {}
        if not isinstance(col,dict) or col.get('active') is not True:continue
        vision=col.get('vision') is True
        movement=col.get('movement') is True
        if not vision and not movement:continue
        # Tamanho em quadrados: lado de quadrado uniforme em pixels.
        x=limited_number(obj.get('x'),50,0,100)
        y=limited_number(obj.get('y'),50,0,100)
        w=min(100.,limited_number(col.get('widthSquares'),1,.1,40)*100./count)
        h=min(100.,limited_number(col.get('heightSquares'),1,.1,40)*100.*width/(height*count))
        xa=max(0.,x-w/2);xb=min(100.,x+w/2)
        ya=max(0.,y-h/2);yb=min(100.,y+h/2)
        if xb-xa<.001 or yb-ya<.001:continue
        for i,(x1,y1,x2,y2) in enumerate(((xa,ya,xb,ya),(xb,ya,xb,yb),(xb,yb,xa,yb),(xa,yb,xa,ya))):
            walls.append({'id':str(obj.get('id','obj'))+':edge:'+str(i),
               'kind':'wall','closed':True,'blocksVision':vision,'blocksMovement':movement,
               'x1':x1,'y1':y1,'x2':x2,'y2':y2})

# V1.7 — parâmetros de combate não podem ser alterados por jogadores.
def clean_combat_rules(raw):
    d=raw if isinstance(raw,dict) else {}
    return {'policy':'advisory' if d.get('policy')=='advisory' else 'strict',
            'applyCover':d.get('applyCover') is not False,
            'wallsBlock':d.get('wallsBlock') is not False}

def combat_distance(scene,src,dst):
    grid=scene.get('grid') or {}
    w=max(1.,float(scene.get('artWidth') or 1000.))
    h=max(1.,float(scene.get('artHeight') or w*.65))
    cols=max(2.,float(grid.get('cols') or 24.))
    scale=max(.01,float(grid.get('scale') or 1.5))
    dx=(float(src['x'])-float(dst['x']))*cols/100.
    dy=(float(src['y'])-float(dst['y']))*cols*h/(100.*w)
    return math.hypot(dx,dy)*scale

def combat_reach(weapon):
    if not isinstance(weapon,dict):return None
    txt=str(weapon.get('range') or '').replace(',','.').lower().strip()
    if not txt:return (1.5,1.5) if weapon.get('attackStyle')=='melee' else None
    match=re.search(r'(\d+(?:\.\d+)?)\s*(?:[/\-–]\s*(\d+(?:\.\d+)?))?',txt)
    if not match:return None
    mult=.3048 if re.search(r'\b(?:p[eé]s|feet|ft|foot)\b',txt) else 1.
    near=float(match.group(1))*mult
    far=float(match.group(2))*mult if match.group(2) else near
    if not 0<near<=far<=10000:return None
    return near,far

def ray_blocked(ax,ay,bx,by,walls,purpose='vision'):
    # Segmentos do mapa em coordenadas percentuais. Não revelar através de paredes ou portas fechadas.
    for w in walls:
        if purpose=='movement' and w.get('blocksMovement') is False:continue
        if purpose=='vision' and w.get('blocksVision') is False:continue
        if w['kind']=='door' and not w['closed']:continue
        cx,cy,dx,dy=w['x1'],w['y1'],w['x2'],w['y2']
        den=(bx-ax)*(dy-cy)-(by-ay)*(dx-cx)
        if abs(den)<1e-9:continue
        t=((cx-ax)*(dy-cy)-(cy-ay)*(dx-cx))/den
        u=((cx-ax)*(by-ay)-(cy-ay)*(bx-ax))/den
        if .001<t<.999 and 0<=u<=1:return True
    return False



# === V1.10 — custos explícitos e economia de ações ===
def clean_special_cost(value, kind):
    d=value if isinstance(value,dict) else {}
    default={'dash':'action','flight':'free','teleport':'free'}[kind]
    return {'action':choice(d.get('action'),('free','action','bonus','reaction'),default),
            'resourceType':choice(d.get('resourceType'),('none','class','slot'),'none'),
            'resourceName':safe_text(d.get('resourceName'),100),
            'amount':as_int(d.get('amount'),1,1,100),
            'slotLevel':as_int(d.get('slotLevel'),1,1,9)}

def action_economy(scene, cid):
    """Economia por rodada; a reação retorna no INÍCIO do turno do personagem."""
    key=movement_round_key(scene)
    root=STATE.setdefault('actionEconomy',{'key':'','characters':{}})
    if root.get('key')!=key:
        # Preserva reações ao atravessar uma rodada: a recuperação ocorre no turno próprio.
        previous=root.get('characters',{})
        root.clear();root.update({'key':key,'characters':{
            k:{'action':0,'bonus':0,'reaction':as_int(v.get('reaction'),0,0,20)}
            for k,v in previous.items() if isinstance(v,dict)},'turnSignature':''})
    characters=root.setdefault('characters',{})
    combat=scene.get('combat') or {}
    actor=safe_text(combat.get('turnActorTokenId'),140) if isinstance(combat,dict) else ''
    signature=':'.join((key,safe_text(combat.get('id'),80),str(combat.get('turnIndex','')),actor)) if actor else ''
    if signature and signature!=root.get('turnSignature'):
        root['turnSignature']=signature
        for token in scene.get('tokens',[]):
            if token.get('id')==actor and token.get('characterId'):
                owner=str(token['characterId'])
                characters.setdefault(owner,{'action':0,'bonus':0,'reaction':0})['reaction']=0
                break
    return characters.setdefault(str(cid),{'action':0,'bonus':0,'reaction':0})

# === V1.13: múltiplos ataques com a MESMA ação, limite por ficha. ===
def attack_counter(scene,cid):
    key=movement_round_key(scene)
    root=STATE.setdefault('combatV113',{'key':'','characters':{}})
    if root.get('key')!=key:
        root.clear();root.update({'key':key,'characters':{}})
    return root.setdefault('characters',{}).setdefault(str(cid),{'used':0})

def attack_limit(snapshot):
    return as_int(((snapshot or {}).get('profile') or {}).get('attacksPerAction',1),1,1,6)

def reserve_attack(scene,cid,snapshot,payload):
    rules=clean_movement_rules(scene.get('movementRules'))
    if not (rules['economyEnabled'] and movement_round_key(scene)):
        return
    entry=attack_counter(scene,cid)
    limit=attack_limit(snapshot)
    if entry['used']>=limit and rules['policy']=='strict':
        fail(403,f'Limite de {limit} ataque(s) por ação nesta rodada já utilizado.')
    if entry['used']==0:
        economy_consume(scene,cid,'action',[])
    entry['used']+=1
    payload['attackIndex']=entry['used']
    payload['attacksPerAction']=limit
    payload['attackRound']=movement_round_key(scene)
    payload['actionCost']='action'
    payload['economyReserved']=False  # restituição dedicada no ACK

def rollback_attack(scene,cid,payload):
    if not payload.get('attackRound') or movement_round_key(scene)!=payload.get('attackRound'):
        return
    entry=attack_counter(scene,cid)
    entry['used']=max(0,as_int(entry.get('used'),0)-1)
    if not entry['used']:
        economy_restore(scene,cid,'action')

# === V1.14: efeitos/condições compartilhados, exclusivamente geridos pelo Mestre. ===
# O servidor é a fonte da verdade para a duração; a Mesa tem condições locais próprias.
EFFECT_PRESETS = ('Agarrado','Amedrontado','Atordoado','Caído','Cego','Enfeitiçado',
                  'Envenenado','Exausto','Incapacitado','Invisível','Paralisado',
                  'Petrificado','Restringido','Surdo','Inconsciente')


def effect_view(cid, visible_only=False):
    """Exclui metadados do servidor e, se necessário, efeitos secretos."""
    effects = STATE.setdefault('effectsV114', {}).get(str(cid), [])
    return [{'id':e['id'],'name':e['name'],'remaining':e['remaining'],
             'visible':bool(e.get('visible',True)), 'note':e.get('note','')}
            for e in effects if isinstance(e,dict) and (not visible_only or e.get('visible',True))]


def effect_turn_signature(scene):
    if not isinstance(scene, dict):return ''
    combat=scene.get('combat') or {}
    actor=safe_text(combat.get('turnActorTokenId'),140)
    if not actor or not combat.get('round'):return ''
    # A identificação do combate impede misturar turnos de encontros diferentes.
    return ':'.join((safe_text(scene.get('mapId'),140),safe_text(combat.get('id'),100),
                     str(as_int(combat.get('round'),1,1,1000000)),
                     str(as_int(combat.get('turnIndex'),0,0,100000)),actor))


def advance_effects(old_scene, new_scene):
    """Desconta UMA vez no início da vez de cada personagem; reenvios são idempotentes.

    A primeira publicação de uma cena/novo combate não é um avanço de turno.
    """
    old_sig=effect_turn_signature(old_scene)
    new_sig=effect_turn_signature(new_scene)
    if not new_sig or new_sig==old_sig:return []
    if not old_sig:
        # Se os efeitos já existem, não expirá-los ao iniciar o combate.
        for entries in STATE.setdefault('effectsV114', {}).values():
            for e in entries:e['lastTurnSignature']=new_sig
        return []
    old_combat=(old_scene or {}).get('combat') or {}
    new_combat=(new_scene or {}).get('combat') or {}
    old_id=safe_text(old_combat.get('id'),100)
    new_id=safe_text(new_combat.get('id'),100)
    if old_id and new_id and old_id!=new_id:
        # Novo encontro: não conta um turno que não foi jogado.
        for entries in STATE.setdefault('effectsV114', {}).values():
            for e in entries:e['lastTurnSignature']=new_sig
        return []
    actor=safe_text(new_combat.get('turnActorTokenId'),140)
    token=next((t for t in new_scene.get('tokens',[]) if isinstance(t,dict) and t.get('id')==actor),None)
    cid=safe_text((token or {}).get('characterId'),150)
    if not cid:return []
    entries=STATE.setdefault('effectsV114',{}).get(cid,[])
    expired=[]
    for e in list(entries):
        if e.get('lastTurnSignature')==new_sig:continue
        e['lastTurnSignature']=new_sig
        if e.get('remaining',0)>0:
            e['remaining']-=1
            if e['remaining']==0:
                entries.remove(e)
                expired.append({'characterId':cid,'name':e['name'],'visible':e.get('visible',True)})
                if e.get('visible',True):
                    for p in STATE.get('players',{}).values():
                        if cid in p.get('characters',[]) or p.get('characterId')==cid:
                            p['receipts']=([{'id':new_token(10),'type':'effect_expire','status':'aplicada',
                                'summary':'Efeito encerrado: '+e['name'],'at':int(time.time())}]
                                +p.get('receipts',[]))[:70]
    return expired


# === V1.13: concentração com testes de Constituição após perda de PV. ===
def combat_summary(p):
    scene=STATE.get('scene') or {}
    cid=p.get('characterId') or p['id']
    if not movement_round_key(scene):
        return None
    rules=clean_movement_rules(scene.get('movementRules'))
    return {'enabled':rules['economyEnabled'],
        'attacksUsed':attack_counter(scene,cid)['used'],
        'attacksPerAction':attack_limit(p.get('snapshot')),
        'reactionUsed':int(action_economy(scene,cid).get('reaction',0))}

def concentration_damage(cid,old_snapshot,new_snapshot):
    active=STATE.setdefault('concentrationV113',{}).get(str(cid))
    if not active or not isinstance(old_snapshot,dict) or not isinstance(new_snapshot,dict):return
    if 'hp' not in old_snapshot or 'hp' not in new_snapshot:return
    old_hp=as_int(old_snapshot.get('hp'),0,-1000,999999)
    new_hp=as_int(new_snapshot.get('hp'),0,-1000,999999)
    if new_hp>=old_hp:return
    if new_hp<=0:
        STATE['concentrationV113'].pop(str(cid),None)
        return
    damage=old_hp-new_hp
    pending=active.setdefault('pending',[])
    if len(pending)<10:pending.append({'dc':max(10,damage//2),'damage':damage})

def concentration_roll(snapshot,dc):
    fields={f.get('label'):f.get('value') for section in (snapshot or {}).get('sections',[])
            for f in section.get('fields',[])}
    score=as_int(fields.get('Constituição'),10,1,50)
    modifier=(score-10)//2
    save_prof=bool(((snapshot or {}).get('proficiencies') or {}).get('saves',{}).get('Constituição'))
    level=as_int(fields.get('Nível'),1,1,100)
    bonus=modifier+(min(6,2+(level-1)//4) if save_prof else 0)
    result=perform_roll('1d20'+('+' if bonus>=0 else '')+str(bonus))
    result['dc']=dc;result['success']=result['total']>=dc
    return result


def economy_consume(scene, cid, kind, warnings):
    if kind=='free' or not movement_round_key(scene):return False
    rules=clean_movement_rules(scene.get('movementRules'))
    if not rules['economyEnabled']:return False
    counters=action_economy(scene,cid)
    if counters[kind]>=1:
        msg={'action':'ação já utilizada nesta rodada', 'bonus':'ação bônus já utilizada nesta rodada',
             'reaction':'reação já utilizada nesta rodada'}[kind]
        if rules['policy']=='strict':fail(403,msg.capitalize()+'.')
        warnings.append(msg)
    counters[kind]+=1
    return True

def economy_restore(scene,cid,kind):
    if kind in ('action','bonus','reaction') and movement_round_key(scene):
        c=action_economy(scene,cid);c[kind]=max(0,int(c.get(kind,0))-1)

def charge_resource(snapshot, setting, policy, warnings):
    typ=setting['resourceType'];n=setting['amount']
    if typ=='none':return None
    if not isinstance(snapshot,dict):fail(409,'Ficha ainda não foi publicada.')
    if typ=='class':
        name=setting['resourceName'].strip()
        if not name:fail(422,'O mestre precisa selecionar o recurso de classe cobrado.')
        target=next((r for r in snapshot.get('classResources',[])
                     if str(r.get('name','')).casefold()==name.casefold()),None)
        if target is None:fail(409,'Seu personagem não possui o recurso: '+name+'.')
        have=as_int(target.get('current'),0,0,99999)
        if have<n:
            if policy=='strict':fail(409,'Recurso insuficiente: '+name+'.')
            warnings.append('recurso '+name+' insuficiente (nenhum ponto foi descontado)')
            return None
        target['current']=have-n
        return {'type':'class','name':safe_text(target.get('name'),100),'amount':n}
    level=str(setting['slotLevel'])
    target=(snapshot.get('spellSlots') or {}).get(level)
    have=as_int((target or {}).get('current'),0,0,99)
    if not target:fail(409,'A ficha não possui espaços do '+level+'º círculo.')
    if have<n:
        if policy=='strict':fail(409,'Espaços de magia insuficientes no '+level+'º círculo.')
        warnings.append('espaços de '+level+'º círculo insuficientes (nada descontado)')
        return None
    target['current']=have-n
    return {'type':'slot','level':int(level),'amount':n}

# === V1.8 — movimento tático validado no servidor ===
def clean_movement_rules(raw):
    data=raw if isinstance(raw,dict) else {}
    zones=[]
    for z in (data.get('zones') or [])[:120]:
        if not isinstance(z,dict):continue
        kind=choice(z.get('kind'),('difficult','blocked'),'difficult')
        x1=limited_number(z.get('x1'),0,0,100);x2=limited_number(z.get('x2'),0,0,100)
        y1=limited_number(z.get('y1'),0,0,100);y2=limited_number(z.get('y2'),0,0,100)
        if abs(x1-x2)<.12 or abs(y1-y2)<.12:continue
        zones.append({'id':safe_text(z.get('id'),80),'name':safe_text(z.get('name'),80),
            'kind':kind,'x1':min(x1,x2),'x2':max(x1,x2),'y1':min(y1,y2),'y2':max(y1,y2)})
    return {'policy':'strict' if data.get('policy')=='strict' else 'advisory',
      'wallsBlock':data.get('wallsBlock') is not False,
      'terrainEnabled':data.get('terrainEnabled') is not False,
      'limitCombat':data.get('limitCombat') is not False,
      'dashLimit':as_int(data.get('dashLimit'),1,0,4),
      'allowFlight':data.get('allowFlight') is not False,
      'allowTeleport':bool(data.get('allowTeleport',False)),
      'teleportRange':limited_number(data.get('teleportRange'),9,1,180),
      'teleportLimit':as_int(data.get('teleportLimit'),1,0,6),
      'teleportRequiresSight':data.get('teleportRequiresSight') is not False,
      'economyEnabled':bool(data.get('economyEnabled',False)),
      'turnEnforced':bool(data.get('turnEnforced',False)),
      'specialCosts':{k:clean_special_cost((data.get('specialCosts') or {}).get(k), k)
                      for k in ('dash','flight','teleport')},
      'zones':zones}

# V1.12 — aplica o turno apenas quando o mestre ativar a regra.
# Reações permanecem permitidas fora do próprio turno; ações livres
# de combate também obedecem à vez, exceto reações explícitas.
def check_combat_turn(scene, player, action_kind='action'):
    rules=clean_movement_rules(scene.get('movementRules'))
    if not rules['turnEnforced'] or rules['policy']!='strict':return
    combat=scene.get('combat') or {}
    if not isinstance(combat,dict) or not combat.get('round'):return
    if action_kind=='reaction':return
    # Quando não há participante ativo identificado, não quebrar mapas antigos.
    actor=combat.get('turnActorTokenId')
    if not actor:return
    cid=player.get('characterId') or player['id']
    own=any(t.get('id')==actor and t.get('characterId')==cid for t in scene.get('tokens',[]))
    if not own:fail(403,'Aguarde sua vez na iniciativa para realizar esta ação.')

def movement_round_key(scene):
    combat=scene.get('combat') or {}
    if not isinstance(combat,dict) or not combat.get('round'):return ''
    return safe_text(scene.get('mapId'),140)+':'+str(as_int(combat.get('round'),1,1,100000))

def movement_meter_speed(snapshot):
    profile=(snapshot or {}).get('profile') or {}
    speed=limited_number(profile.get('speed'),0,0,150)
    if speed<=0:
        for section in (snapshot or {}).get('sections',[]):
            for field in section.get('fields',[]):
                if str(field.get('label','')).lower() in ('deslocamento','velocidade','speed'):
                    found=re.search(r'\d+(?:[.,]\d+)?',str(field.get('value','')))
                    if found:speed=limited_number(found.group().replace(',','.'),0,0,150)
                    break
    return speed if speed>0 else 9.0

def movement_usage(scene, player_id):
    key=movement_round_key(scene)
    if not key:return 0.0
    used=STATE.setdefault('movementUsage',{'key':'','values':{}})
    if used.get('key')!=key:
        used['key']=key;used['values']={}
    return float(used.get('values',{}).get(player_id,0))

# === V1.9 — ações especiais por personagem, sem autorização a cada uso ===
def special_character(scene, character_id):
    # Modo voo permanece pela rodada; dash/teleporte reiniciam a cada nova rodada.
    container=STATE.setdefault('movementSpecial', {'mapId':'','characters':{}})
    mid=str(scene.get('mapId') or '')
    if container.get('mapId')!=mid:
        container.clear();container.update({'mapId':mid,'characters':{}})
    chars=container.setdefault('characters',{})
    record=chars.setdefault(str(character_id), {'round':'','dashes':0,'teleports':0,'flying':False})
    key=movement_round_key(scene)
    if record.get('round')!=key:
        record['round']=key;record['dashes']=0;record['teleports']=0
    return record

def flight_speed(snapshot):
    profile=(snapshot or {}).get('profile') or {}
    return limited_number(profile.get('flightSpeed'),0,0,150)

def effective_speed(snapshot, special):
    if special.get('flying'):
        return flight_speed(snapshot) or movement_meter_speed(snapshot)
    return movement_meter_speed(snapshot)

def available_budget(snapshot, special):
    speed=effective_speed(snapshot,special)
    return speed*(1+max(0,as_int(special.get('dashes'),0,0,10)))

def live_position_visible(p,x,y):
    scene=STATE.get('scene') or {}
    if clean_vision_rules(scene.get('visionRules')).get('mode')!='dynamic':
        return True  # A V1.9 não interpreta pixels da névoa manual.
    visible=vision_of_player(p) or {}
    mask=visible.get('visibility') or {}
    cols=int(mask.get('cols') or 0);rows=int(mask.get('rows') or 0)
    bits=mask.get('current') or ''
    if cols<1 or rows<1 or len(bits)!=cols*rows:return False
    c=min(cols-1,max(0,int(float(x)*cols/100)))
    r=min(rows-1,max(0,int(float(y)*rows/100)))
    return bits[r*cols+c]=='1'

def terrain_at(z,x,y):
    return z['x1']<=x<=z['x2'] and z['y1']<=y<=z['y2']

def movement_result(scene,start,end, mode='ground'):
    rules=clean_movement_rules(scene.get('movementRules'))
    dist=combat_distance(scene,start,end)
    obstacles=[];zones=rules['zones'] if rules['terrainEnabled'] and mode!='flight' else []
    ax=float(start['x']);ay=float(start['y']);bx=float(end['x']);by=float(end['y'])
    if rules['wallsBlock']:
        walls=clean_vision_rules(scene.get('visionRules')).get('walls',[])
        if ray_blocked(ax,ay,bx,by,walls,'movement'):obstacles.append('parede, porta ou objeto bloqueando a passagem')
    def span(z):
        # Liang-Barsky: intercepta o retângulo mesmo se for mais estreito
        # que uma amostra de grade. O caminho é sempre um segmento reto.
        dx=bx-ax;dy=by-ay;lo=0.;hi=1.
        for P,Q in ((-dx,ax-z['x1']),(dx,z['x2']-ax),(-dy,ay-z['y1']),(dy,z['y2']-ay)):
            if abs(P)<1e-12:
                if Q<0:return None
            else:
                r=Q/P
                if P<0:lo=max(lo,r)
                else:hi=min(hi,r)
                if lo>hi:return None
        return lo,hi
    intervals=[]
    for z in zones:
        area=span(z)
        if not area:continue
        if z['kind']=='blocked':
            if 'área intransponível' not in obstacles:obstacles.append('área intransponível')
        elif z['kind']=='difficult' and area[1]>area[0]:intervals.append(area)
    # União dos intervalos para zonas difíceis sobrepostas não triplicarem custo.
    covered=0.;end_position=0.
    for lo,hi in sorted(intervals):
        if hi>end_position:
            covered+=hi-max(lo,end_position)
            end_position=hi
    cost=dist*(1+covered)
    return {'meters':round(dist,2),'cost':round(cost,2),'obstacles':obstacles,
        'difficult':cost>dist+.02}


def vision_of_player(p):
    scene=STATE.get('scene')
    if not isinstance(scene,dict):return None
    out=copy.deepcopy(scene)
    rules=clean_vision_rules(scene.get('visionRules'))
    out['actionLock']=bool(scene.get('actionLock',False))
    blocked=STATE.get('removedTokensV119') or {}
    out['spawnBlocked']=bool(blocked.get('mapId')==scene.get('mapId') and p.get('characterId') in blocked.get('characterIds',[]))
    if rules['mode']!='dynamic':
        out['fogStyle']=rules['style']
        out['fogOpacity']=rules['fogOpacity']
        out.pop('visionRules',None)
        return out
    width=max(1,float(scene.get('artWidth') or 1000))
    height=max(1,float(scene.get('artHeight') or (width*0.63)))
    cols=52;rows=max(22,min(70,round(52*height/width)))
    mapkey=str(scene.get('mapId',''))+':'+str(scene.get('mediaId',''))
    allplayers=list(STATE['players'].values()) if rules['scope']=='shared' else [p]
    viewers=[]
    for pp in allplayers:
        char=pp.get('characterId')
        if not char:continue
        snap=pp.get('snapshot') or {}
        prof=snap.get('profile') or {}
        darkvision=float(prof.get('darkvision') or 0) if rules['darkvision'] else 0
        # A ficha Cronaris V1.2 cadastra visão no escuro em METROS.
        # Converter utilizando a escala configurada na grade deste mapa.
        m_per_square=max(.01,float((scene.get('grid') or {}).get('scale') or 1.5))
        radius=max(rules['sight'],darkvision/m_per_square)
        for t in scene.get('tokens',[]):
            if t.get('characterId')==char:
                viewers.append((float(t.get('x') or 0),float(t.get('y') or 0),min(50,radius)))
    gridcols=max(2,float((scene.get('grid') or {}).get('cols') or 25))
    active=[]
    if viewers:
        for row in range(rows):
            for col in range(cols):
                x=(col+.5)*100/cols;y=(row+.5)*100/rows
                for vx,vy,r in viewers:
                    dist=math.hypot((x-vx)*gridcols/100,(y-vy)*gridcols*height/(100*width))
                    within=dist<=r
                    if not within:
                        # Luz ilumina além do alcance base, mas não atravessa paredes.
                        within=dist<=max(22,r*2) and any(
                          math.hypot((x-l['x'])*gridcols/100,(y-l['y'])*gridcols*height/(100*width))<=l['radius']
                          and not ray_blocked(l['x'],l['y'],x,y,rules['walls']) for l in rules['lights'])
                    if within and not ray_blocked(vx,vy,x,y,rules['walls']):
                        active.append(row*cols+col);break
    bits=['0']*(cols*rows)
    for index in active:bits[index]='1'
    live=''.join(bits)
    memory_root=(STATE.setdefault('sharedExplored',{}) if rules['scope']=='shared' else p.setdefault('visionMemory',{}))
    stored=memory_root.get(mapkey,'')
    if len(stored)!=len(live):stored='0'*len(live)
    remembered=''.join('1' if a=='1' or b=='1' else '0' for a,b in zip(stored,live))
    if remembered!=stored:
        memory_root[mapkey]=remembered
        save()
    out['visibility']={'cols':cols,'rows':rows,'current':live,'explored':remembered,
      'style':rules['style'],'opacity':rules['fogOpacity'],'memoryOpacity':rules['memoryOpacity']}
    # Filtro no servidor: não enviar posições/nomes de criaturas ou objetos ainda ocultos pela visão.
    def seen(t):
        try:
            x=float(t.get('x',0));y=float(t.get('y',0))
            col=min(cols-1,max(0,int(x*cols/100)));row=min(rows-1,max(0,int(y*rows/100)))
            return live[row*cols+col]=='1'
        except (ValueError,TypeError):return False
    out['tokens']=[t for t in scene.get('tokens',[]) if seen(t) or t.get('characterId')==p.get('characterId')]
    out['objects']=[t for t in scene.get('objects',[]) if seen(t)]
    out['pins']=[t for t in scene.get('pins',[]) if seen(t)]
    out.pop('visionRules',None) # não vazar paredes ou iluminação de regiões ainda não exploradas
    return out



_cr18_original_vision=vision_of_player
def vision_of_player(p):
    result=_cr18_original_vision(p)
    if result is None:return None
    scene=STATE.get('scene') or {}
    if not scene.get('movementRules'):return result
    rules=clean_movement_rules(scene.get('movementRules'))
    # Não divulgar a localização de terrenos não explorados na névoa dinâmica.
    visibility=result.get('visibility')
    if visibility:
        cols=visibility.get('cols',0);rows=visibility.get('rows',0);bits=visibility.get('current','')
        def visible_zone(z):
            x=(z['x1']+z['x2'])/2;y=(z['y1']+z['y2'])/2
            c=min(cols-1,max(0,int(x*cols/100)));r=min(rows-1,max(0,int(y*rows/100)))
            return 0<=r*cols+c<len(bits) and bits[r*cols+c]=='1'
        rules['zones']=[z for z in rules['zones'] if visible_zone(z)]
    result['movementRules']=rules
    # Movimento pode mostrar paredes apenas quando já estão visíveis ao personagem.
    walls=clean_vision_rules(scene.get('visionRules')).get('walls',[])
    if visibility:
        result['movementWalls']=[w for w in walls if visible_zone({'x1':w['x1'],'x2':w['x2'],'y1':w['y1'],'y2':w['y2']})]
    else:result['movementWalls']=[] # não revelar passagens secretas sob a névoa manual
    roundkey=movement_round_key(scene)
    special=special_character(scene,p.get('characterId') or p['id'])
    snap=p.get('snapshot') or {};base=effective_speed(snap,special)
    budget=available_budget(snap,special)
    used=movement_usage(scene,p.get('characterId') or p['id']) if roundkey else 0
    result['movementStatus']={'inCombat':bool(roundkey),'spent':round(used,2),
        'speed':round(budget,2),'baseSpeed':round(base,2),
        'remaining':round(max(0.,budget-used),2),
        'flightSpeed':round(flight_speed(snap),2),'flying':bool(special.get('flying')),
        'dashes':int(special.get('dashes',0)),'teleports':int(special.get('teleports',0)),
        'economy':(dict(action_economy(scene,p.get('characterId') or p['id']))
                   if roundkey and rules.get('economyEnabled') else None),
        'round':(scene.get('combat') or {}).get('round') if roundkey else None,
        'attacksUsed':attack_counter(scene,p.get('characterId') or p['id'])['used'] if roundkey else 0,
        'attacksPerAction':attack_limit(snap)}
    return result


def allowed_permissions(p):
    defaults = {'editSheet': True, 'inventory': True, 'resources': True, 'dice': True,
                'abilities': True, 'map': True}
    return {k: bool((p or {}).get(k, v)) for k, v in defaults.items()}


def sheet_fields(snapshot):
    return {f.get('id'): f for sec in (snapshot or {}).get('sections', []) for f in sec.get('fields', []) if f.get('id')}


def player_allowed_media(p):
    snap = p.get('snapshot') or {}
    scene = STATE.get('scene') or {}
    ids = {snap.get('portraitMediaId'), snap.get('tokenMediaId'), scene.get('mediaId') if p['permissions'].get('map') else None}
    ids.update(item.get('mediaId') for item in snap.get('inventory', []))
    ids.update(p.get('ownedMedia', []))
    if p['permissions'].get('map'):
        safe=vision_of_player(p) or {}
        ids.update(t.get('portraitMediaId') for t in safe.get('tokens', []))
        ids.update(o.get('mediaId') for o in safe.get('objects', []))
    return {x for x in ids if isinstance(x, str) and x}


def perform_roll(expr):
    expr = str(expr).lower().replace(' ', '')[:100]
    if not re.fullmatch(r'[+-]?(?:\d{0,2}d\d{1,3}|\d{1,5})(?:[+-](?:\d{0,2}d\d{1,3}|\d{1,5})){0,12}', expr):
        fail(422, 'Use expressões como 1d20+3, 2d6 ou 1d8-1.')
    parts = re.findall(r'[+-]?[^+-]+', expr)
    total = 0
    details = []
    dice_count = 0
    for part in parts:
        sign = -1 if part.startswith('-') else 1
        term = part.lstrip('+-')
        if 'd' in term:
            nstr, sides = term.split('d', 1)
            n, sides = int(nstr or '1'), int(sides)
            if n < 1 or sides < 2 or sides > 1000 or dice_count + n > 100:
                fail(422, 'Limite: até 100 dados de 2 a 1000 lados.')
            dice_count += n
            values = [secrets.randbelow(sides) + 1 for _ in range(n)]
            subtotal = sum(values) * sign
            details.append(f'{"−" if sign < 0 else "+"}{n}d{sides} {values}')
        else:
            subtotal = int(term) * sign
            details.append(f'{subtotal:+d}')
        total += subtotal
    return {'expression': expr, 'total': total, 'details': ', '.join(details)[:700]}



# Modelo de fichas personalizáveis V1.2. As fórmulas de HP abaixo são um
# ponto de partida estilo D&D 5e, nunca uma imposição às regras caseiras.
STATS = ['Força','Destreza','Constituição','Inteligência','Sabedoria','Carisma']
CLASS_DIE = {'bárbaro':12,'barbaro':12,'guerreiro':10,'paladino':10,'patrulheiro':10,
             'monge':8,'ladino':8,'bardo':8,'clérigo':8,'clerigo':8,'druida':8,'bruxo':8,
             'artífice':8,'artifice':8,'mago':6,'feiticeiro':6}
SKILL_NAMES = ['Acrobacia','Adestrar Animais','Arcanismo','Atletismo','Atuação',
               'Enganação','Furtividade','História','Intimidação','Intuição',
               'Investigação','Medicina','Natureza','Percepção','Persuasão',
               'Prestidigitação','Religião','Sobrevivência']

def as_int(value, default=0, lo=-10000, hi=100000):
    try: return max(lo, min(hi, int(value)))
    except (ValueError, TypeError): return default

def clean_profile(data, existing=None):
    d = data if isinstance(data, dict) else {}
    out = dict(existing or {})
    for k in ('background','alignment','category','size','darkvisionUnit','hitPointMode',
              'hitPointMethod','personality','ideals','bonds','flaws','features','senses',
              'description','experience','subclass','hitDiceRolls','theme'):
        if k in d: out[k] = safe_text(d[k], 2400 if k in ('features','description','personality','ideals','bonds','flaws','hitDiceRolls') else 200)
    for k in ('inspiration','darkvision','speed','hitDie','manualHp','tempHp','hitDiceSpent','armorBase','flightSpeed','attacksPerAction'):
        if k in d: out[k] = as_int(d[k], as_int(out.get(k),0), 0, 99999)
    out['attacksPerAction']=as_int(out.get('attacksPerAction',1),1,1,6)
    if out.get('theme') not in ('auto','classic','arcane','stealth','warrior','divine','nature'):
        out['theme']='auto'
    c = str(out.get('category') or 'Jogador')[:70]
    out['category'] = c
    return out

def clean_proficiencies(raw, existing=None):
    d=raw if isinstance(raw,dict) else {}
    old=existing if isinstance(existing,dict) else {}
    skills={}
    v=d.get('skills',old.get('skills',{}))
    if isinstance(v,dict):
        for k in SKILL_NAMES:
            if v.get(k) in (True,'proficient','expert'):
                skills[k]='expert' if v[k]=='expert' else True
    saves={}
    v=d.get('saves',old.get('saves',{}))
    if isinstance(v,dict):
        for k in STATS:
            if v.get(k): saves[k]=True
    out={'skills':skills,'saves':saves}
    for k in ('languages','weapons','armor','tools'):
        v=d.get(k,old.get(k,[]))
        if isinstance(v,str):v=[x.strip() for x in v.split(',') if x.strip()]
        out[k]=[safe_text(x,70) for x in v[:50] if safe_text(x,70)] if isinstance(v,list) else []
    return out

def clean_resources(v, existing=None):
    if v is None: v=existing or []
    if not isinstance(v,list): return []
    out=[]
    for i,r in enumerate(v[:35]):
        if not isinstance(r,dict):continue
        name=safe_text(r.get('name'),100)
        if not name:continue
        total=as_int(r.get('max'),0,0,99999)
        out.append({'id':safe_text(r.get('id'),80) or ('res_'+str(i)), 'name':name,
                    'current':as_int(r.get('current'),total,0,99999), 'max':total,
                    'recharge':r.get('recharge') if r.get('recharge') in ('short','long','manual','turn') else 'long',
                    'description':safe_text(r.get('description'),500)})
    return out

def clean_spell_slots(value, previous=None):
    if value is None: value=previous or {}
    if not isinstance(value,dict):return {}
    out={}
    for level in range(1,10):
        r=value.get(str(level),{})
        if not isinstance(r,dict):continue
        mx=as_int(r.get('max'),0,0,99)
        current=as_int(r.get('current'),mx,0,mx)
        if mx:out[str(level)]={'current':current,'max':mx}
    return out

def calc_hp(fields, profile, old=None):
    level=as_int(fields.get('Nível'),1,1,100)
    con=as_int(fields.get('Constituição'),10,1,50)
    conmod=(con-10)//2
    clas=str(fields.get('Classe','')).strip().lower()
    die=as_int(profile.get('hitDie'),CLASS_DIE.get(clas,8),4,20)
    if die not in (4,6,8,10,12,20):die=8
    profile['hitDie']=die
    mode=profile.get('hitPointMode','average')
    if mode=='manual':return max(1,as_int(profile.get('manualHp') or fields.get('PV máximo'),10,1,99999))
    # No modo de média, usa dado cheio no nível 1 e média arredondada para cima nos demais.
    if mode=='roll':
        rolls=profile.get('hitDiceRolls','')
        if isinstance(rolls,str):
            try:rolls=json.loads(rolls)
            except:rolls=[]
        if not isinstance(rolls,list):rolls=[]
        rolls=[as_int(v,1,1,die) for v in rolls[:99]]
        while len(rolls)<level-1:rolls.append(secrets.randbelow(die)+1)
        rolls=rolls[:level-1]
        profile['hitDiceRolls']=json.dumps(rolls)
        return max(1,die+conmod)+sum(max(1,x+conmod) for x in rolls)
    return max(1,die+conmod)+max(0,level-1)*max(1,(die//2+1)+conmod)

def fill_stats(fields):
    result={}
    for k,v in (fields or {}).items():
        if k in STATS:result[k]=str(as_int(v,10,1,50))
        elif k=='Nível':result[k]=str(as_int(v,1,1,100))
        elif k in ('PV máximo','Classe de Armadura','Deslocamento','Mana máxima','Mana atual'):
            result[k]=safe_text(v,100)
        elif k in ('Classe','Raça','Antecedente','Subclasse','Iniciativa'):
            result[k]=safe_text(v,130)
    for k in STATS:result.setdefault(k,'10')
    result.setdefault('Nível','1')
    return result

def update_snapshot_profile(snap, payload):
    fields=fill_stats(payload.get('fields') or {})
    fieldmap=sheet_fields(snap)
    for key,val in fields.items():
        field=next((f for f in fieldmap.values() if str(f.get('label','')).lower()==key.lower()),None)
        if field:field['value']=val
        else:
            if not snap.get('sections'):snap['sections']=[{'title':'Dados do personagem','fields':[]}]
            snap['sections'][0]['fields'].append({'id':'cr_'+secrets.token_hex(7),'label':key,'value':val})
    allfields={f['label']:f.get('value','') for sec in snap.get('sections',[]) for f in sec.get('fields',[])}
    snap['profile']=clean_profile(payload.get('profile'),snap.get('profile'))
    snap['proficiencies']=clean_proficiencies(payload.get('proficiencies'),snap.get('proficiencies'))
    snap['classResources']=clean_resources(payload.get('classResources'),snap.get('classResources'))
    snap['spellSlots']=clean_spell_slots(payload.get('spellSlots'),snap.get('spellSlots'))
    if 'name' in payload:snap['name']=safe_text(payload['name'],100) or snap.get('name','Personagem')
    if 'notes' in payload:snap['notes']=safe_text(payload['notes'],5000)
    if 'kind' in payload:snap['kind']='complete' if payload['kind']=='complete' else 'custom'
    previous_max=as_int(snap.get('maxHp'),10,1,99999)
    maximum=calc_hp(allfields,snap['profile'])
    if snap['profile'].get('hitPointMode')=='manual':maximum=max(1,as_int(allfields.get('PV máximo'),maximum,1,99999))
    snap['maxHp']=maximum
    snap['hp']=maximum if as_int(snap.get('hp'),previous_max)==previous_max else min(maximum,as_int(snap.get('hp'),maximum))
    for f in snap['sections'][0]['fields']:
        if f.get('label')=='PV máximo':f['value']=str(maximum)
    snap['hitDice']={'die':snap['profile']['hitDie'],'total':as_int(allfields.get('Nível'),1,1,100),
                     'spent':as_int(snap['profile'].get('hitDiceSpent'),0,0,100)}
    return snap

def new_character_snapshot(character_id, d):
    name=safe_text(d.get('name'),100) or 'Novo personagem'
    kind='complete' if d.get('kind')=='complete' else 'custom'
    fields=fill_stats(d.get('fields') or {})
    profile=clean_profile(d.get('profile'))
    if not profile.get('hitDie'):
        profile['hitDie']=CLASS_DIE.get(str(fields.get('Classe','')).lower(),8)
    maxhp=calc_hp(fields,profile)
    fields['PV máximo']=str(maxhp)
    fields.setdefault('Classe de Armadura',str(profile.get('armorBase') or 10))
    fields.setdefault('Deslocamento',str(profile.get('speed') or 9))
    first=[{'id':'cr_'+secrets.token_hex(7),'label':k,'value':v} for k,v in fields.items()]
    return {'characterId':character_id,'name':name,'kind':kind,
            'portraitMediaId':'','tokenMediaId':'',
            'sections':[{'title':'Dados do personagem','fields':first}],
            'inventory':[],'wallet':{'pc':0,'pp':0,'pe':0,'po':0,'pl':0},
            'abilities':[],'abilityUses':{},
            'proficiencies':clean_proficiencies(d.get('proficiencies')),
            'profile':profile,'classResources':clean_resources(d.get('classResources')),
            'spellSlots':clean_spell_slots(d.get('spellSlots')),
            'notes':safe_text(d.get('notes'),5000),'hitDice':{'die':profile['hitDie'],
                'total':as_int(fields.get('Nível'),1,1,100),'spent':0},
            'hp':maxhp,'maxHp':maxhp,'ca':as_int(fields.get('Classe de Armadura'),10,1,100),
            'tokenId':None}


class Handler(BaseHTTPRequestHandler):
    server_version = 'Cronaris-LAN/1.9'

    def log_message(self, fmt, *args):
        # Evita registrar convites individuais na saída do servidor.
        clean_path = self.path.split('?', 1)[0]
        if clean_path.startswith('/j/'):
            return
        print(f'[{self.log_date_time_string()}] {self.address_string()}: {fmt % args}')

    def cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type')
        self.send_header('Access-Control-Max-Age', '7200')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')

    def send_json(self, status, obj):
        raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.cors()
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def send_bytes(self, status, b, mime):
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.cors()
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def body(self):
        try:
            size = int(self.headers.get('Content-Length', '-1'))
        except ValueError:
            fail(400, 'Tamanho inválido')
        if size < 0 or size > MAX_JSON:
            fail(413, 'Mensagem excede o limite permitido.')
        try:
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                fail(400, 'Formato de mensagem inválido.')
            return data
        except (ValueError, UnicodeError):
            fail(400, 'JSON inválido.')

    def bearer(self):
        a = self.headers.get('Authorization', '')
        return a[7:].strip() if a.startswith('Bearer ') else ''

    def master(self):
        if not secrets.compare_digest(self.bearer(), STATE['master_key']):
            fail(403, 'Chave do mestre inválida.')

    def player(self):
        key = self.bearer()
        for p in STATE['players'].values():
            if key and secrets.compare_digest(key, p.get('token', '')):
                return p
        fail(403, 'Convite revogado ou inválido.')

    def save_chat_image(self, image, scope, target):
        if image is None:
            return None
        if not isinstance(image,dict):fail(422,'Imagem inválida.')
        mime=image.get('mime')
        if mime not in ('image/png','image/jpeg','image/webp','image/gif'):
            fail(422,'Use PNG, JPG, WebP ou GIF no chat.')
        b64=image.get('data','')
        if not isinstance(b64,str) or len(b64)>4_200_000:fail(413,'A imagem do chat deve ter até 3 MB.')
        try: raw=base64.b64decode(b64,validate=True)
        except (ValueError,base64.binascii.Error):fail(422,'Dados da imagem inválidos.')
        if not raw or len(raw)>3*1024*1024:fail(413,'A imagem do chat deve ter até 3 MB.')
        valid=(mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or \
              (mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff')) or \
              (mime=='image/gif' and raw[:6] in (b'GIF87a',b'GIF89a')) or \
              (mime=='image/webp' and raw[:4]==b'RIFF' and raw[8:12]==b'WEBP')
        if not valid:fail(422,'O conteúdo da imagem não corresponde ao formato informado.')
        mid='chat_'+new_token(16)
        digest=hashlib.sha256(raw).hexdigest()
        (MEDIA_DIR/digest).write_bytes(raw)
        STATE.setdefault('chatMedia',{})[mid]={'hash':digest,'mime':mime,'scope':scope,'target':target}
        return mid

    def record_chat(self, p, message, sender='player', scope='private', image=None, recipient_id=None):
        scope=scope if scope in ('general','private','party') else 'private'
        if sender=='master' and scope=='party':fail(422,'Use o privado do mestre ou o chat geral.')
        if sender=='master' and scope=='general':p=None
        if scope=='private' and not p:fail(422,'Escolha o destinatário da mensagem privada.')
        if scope=='party':
            if sender!='player' or not p:fail(403,'Conversa entre jogadores requer convite de jogador.')
            recipient_id=safe_text(recipient_id,100)
            if recipient_id==p['id'] or recipient_id not in STATE['players']:
                fail(422,'Selecione outro jogador conectado à campanha.')
        msg=safe_text(message,1800)
        if not msg and image is None:fail(422,'Escreva uma mensagem ou escolha uma imagem.')
        target=p['id'] if p else None
        image_target=':'.join(sorted((target,recipient_id))) if scope=='party' else target
        image_id=self.save_chat_image(image,scope,image_target)
        event={'id':new_token(9),'playerId':target,'sender':sender,
               'playerName':p['name'] if p else 'Mestre',
               'scope':scope,'message':msg,'at':time.time()}
        if scope=='party':event['recipientId']=recipient_id
        if image_id:event['imageId']=image_id
        STATE.setdefault('chats',[]).append(event)
        STATE['chats']=STATE['chats'][-600:]
        STATE['revision']+=1
        save()
        return event

    def chat_media(self, mid, p=None):
        meta=STATE.get('chatMedia',{}).get(mid)
        if not meta or not any(c.get('imageId')==mid for c in STATE.get('chats',[])):
            fail(404,'Imagem da conversa indisponível.')
        if p is not None and meta['scope']!='general':
            if meta['scope']=='party':
                if p['id'] not in str(meta.get('target','')).split(':'):
                    fail(403,'Imagem privada de outra conversa.')
            elif meta['target']!=p['id']:
                fail(403,'Imagem privada de outra conversa.')
        src=MEDIA_DIR/meta['hash']
        if not src.is_file():fail(404,'Arquivo da conversa não encontrado.')
        return self.send_bytes(200,src.read_bytes(),meta['mime'])

    def action(self, p, d):
        name = str(d.get('type') or '')
        snap = p.get('snapshot') or {}
        perms = p['permissions']
        payload = {}
        # Regra opcional de turnos: servidor valida, não apenas a interface.
        if name in ('move','dash','teleport','flight','attack','use','ability'):
            live_scene=STATE.get('scene') or {}
            action_kind='action'
            if name=='ability':
                ability_id=safe_text(d.get('abilityId'),140)
                ability=next((a for a in (snap.get('abilities') or []) if a.get('id')==ability_id),None)
                action_name=str((ability or {}).get('actionType') or 'action').casefold()
                if 'reaç' in action_name or 'react' in action_name:action_kind='reaction'
            elif name in ('dash','flight','teleport'):
                action_kind=clean_movement_rules(live_scene.get('movementRules'))['specialCosts'][name]['action']
            check_combat_turn(live_scene,p,action_kind)
        if name in ('move','spawn','attack','dash','flight','teleport') and (STATE.get('scene') or {}).get('actionLock'):
            fail(423,'Cena congelada pelo mestre. Aguarde a liberação.')
        if name in ('ability','use') and d.get('target') and (STATE.get('scene') or {}).get('actionLock'):
            fail(423,'Interações com o mapa suspensas pelo mestre.')
        if name in ('ability','use') and d.get('target'):
            scene=vision_of_player(p) or {}
            allowed={t.get('id') for t in scene.get('tokens',[])}
            if safe_text(d.get('target'),140) not in allowed:
                fail(403,'O alvo não está visível neste mapa.')
        # V1.13: intervenções resolvidas pelo servidor (não ficam aguardando ACK).
        if name in ('reaction_use','concentration_stop','concentration_save'):
            cid=str(p.get('characterId') or p['id'])
            scene=STATE.get('scene') or {}
            conc=STATE.setdefault('concentrationV113',{})
            summary=''
            if name=='reaction_use':
                rules=clean_movement_rules(scene.get('movementRules'))
                if not (movement_round_key(scene) and rules['economyEnabled']):
                    fail(409,'Ative a economia de ações e inicie um combate para registrar reações.')
                if not perms.get('abilities'):fail(403,'Uso de habilidades bloqueado.')
                reason=safe_text(d.get('reason'),140) or 'Reação'
                economy_consume(scene,cid,'reaction',[])
                summary='Reação utilizada: '+reason
            elif name=='concentration_stop':
                if cid not in conc:fail(409,'Nenhuma magia em concentração ativa.')
                summary='Concentração encerrada: '+safe_text(conc[cid].get('name'),120)
                del conc[cid]
            else:
                active=conc.get(cid)
                if not active or not active.get('pending'):
                    fail(409,'Nenhum teste de concentração pendente.')
                if not perms.get('dice'):fail(403,'Rolagens bloqueadas pelo mestre.')
                check=active['pending'].pop(0)
                outcome=concentration_roll(snap,check['dc'])
                summary=('Concentração mantida' if outcome['success'] else 'Concentração perdida')+(
                    f': {outcome["total"]} contra CD {outcome["dc"]} ({outcome["details"]}).')
                if not outcome['success']:conc.pop(cid,None)
                STATE.setdefault('activity',[]).append({'id':new_token(10),'type':'roll',
                    'playerId':p['id'],'playerName':p.get('name','Jogador'),
                    'characterId':cid,'public':True,'expression':outcome['expression'],
                    'total':outcome['total'],'details':summary,'at':time.time()})
                STATE['activity']=STATE['activity'][-150:]
            receipt={'id':new_token(10),'type':name,'status':'aplicada','summary':summary,'at':int(time.time())}
            p['receipts']=([receipt]+p.get('receipts',[]))[:70]
            STATE['revision']+=1;save()
            return receipt
        if name == 'create_character':
            character_id = 'cr_'+new_token(9).replace('-', '').replace('_','')
            draft = new_character_snapshot(character_id, d)
            p.setdefault('characters', []).append(character_id)
            p.setdefault('snapshots', {})[character_id] = draft
            p['characterId'] = character_id
            p['snapshot'] = draft
            payload = {'name':draft['name'],'kind':draft['kind'],'sections':draft['sections'],'notes':draft['notes'],
                       'profile':draft['profile'],'proficiencies':draft['proficiencies'],
                       'classResources':draft['classResources'],'spellSlots':draft.get('spellSlots',{}),'maxHp':draft['maxHp'],'hitDice':draft['hitDice']}
        elif name == 'profile_update':
            if not isinstance(d.get('fields'),dict): fail(422,'Dados inválidos da ficha.')
            update_snapshot_profile(snap,d)
            p.setdefault('snapshots',{})[p['characterId']]=snap
            payload={'name':snap['name'],'kind':snap['kind'],'notes':snap['notes'],
                     'fields':{f['label']:f['value'] for sec in snap['sections'] for f in sec['fields']},
                     'profile':snap['profile'],'proficiencies':snap['proficiencies'],
                     'classResources':snap['classResources'],'spellSlots':snap.get('spellSlots',{}),'hitDice':snap['hitDice'],
                     'maxHp':snap['maxHp']}
        elif name == 'spawn':
            if not perms.get('map'):fail(403,'Mapa indisponível para este convite.')
            scene=STATE.get('scene')
            if not isinstance(scene,dict) or not scene.get('mapId'):
                fail(409,'O mestre precisa apresentar um mapa primeiro.')
            if not snap or snap.get('characterId')!=p.get('characterId'):
                fail(409,'Crie ou selecione seu personagem antes de colocá-lo no mapa.')
            blocked=STATE.get('removedTokensV119') or {}
            if blocked.get('mapId')==scene.get('mapId') and p['characterId'] in blocked.get('characterIds',[]):
                fail(403,'O Mestre retirou seu token desta cena. Aguarde que ele coloque o personagem novamente.')
            if any(t.get('characterId')==p['characterId'] for t in scene.get('tokens',[])):
                fail(409,'Seu personagem já tem um token nesta cena. Arraste-o para movimentá-lo.')
            try:x,y=float(d.get('x')),float(d.get('y'))
            except (ValueError,TypeError):fail(422,'Escolha uma posição válida no mapa.')
            if not (0<=x<=100 and 0<=y<=100):fail(422,'Posição fora do mapa.')
            mr=clean_movement_rules(scene.get('movementRules'))
            if mr['policy']=='strict' and mr['terrainEnabled'] and any(z['kind']=='blocked' and terrain_at(z,x,y) for z in mr['zones']):
                fail(403,'Não é possível colocar o token em terreno intransponível.')
            shape=choice(d.get('shape'),('circle','square'),'circle')
            size=as_int(d.get('size'),42,16,96)
            tid='cr_tok_'+new_token(12).replace('-','').replace('_','')
            picture=snap.get('tokenMediaId') or snap.get('portraitMediaId') or ''
            token={'id':tid,'characterId':p['characterId'],'name':safe_text(snap.get('name'),100),
                'x':round(x,3),'y':round(y,3),'shape':shape,'size':size,
                'sizeRatio':size/max(1,float(scene.get('artWidth') or 1000)),
                'portraitMediaId':picture}
            scene.setdefault('tokens',[]).append(token)
            payload={'mapId':scene['mapId'],'tokenId':tid,'x':token['x'],'y':token['y'],
                     'shape':shape,'size':size,'portraitMediaId':picture}
        elif name == 'attack':
            if not perms.get('map'):fail(403,'Mapa indisponível.')
            scene=STATE.get('scene') or {}
            if not scene.get('mapId'):fail(409,'Nenhuma cena apresentada.')
            own=next((t for t in scene.get('tokens',[]) if t.get('characterId')==p.get('characterId')),None)
            if not own:fail(409,'Posicione seu personagem no mapa antes de atacar.')
            weapon_id=safe_text(d.get('stackId'),140)
            weapon=next((i for i in snap.get('inventory',[]) if i.get('id')==weapon_id),None)
            if not weapon or weapon.get('type')!='weapon' or not weapon.get('equipped'):
                fail(403,'Escolha uma arma equipada do seu personagem.')
            target_id=safe_text(d.get('target'),140)
            visible=vision_of_player(p) or {}
            target=next((t for t in visible.get('tokens',[]) if t.get('id')==target_id),None)
            if not target or target['id']==own['id']:
                fail(403,'Escolha um alvo visível que não seja seu próprio token.')
            rules=clean_combat_rules(scene.get('combatRules'))
            if rules['policy']=='strict':
                if rules['applyCover'] and target.get('cr17Cover')=='full':
                    fail(403,'Alvo sob cobertura total.')
                walls=clean_vision_rules(scene.get('visionRules')).get('walls',[])
                if rules['wallsBlock'] and ray_blocked(float(own['x']),float(own['y']),float(target['x']),float(target['y']),walls,'movement'):
                    fail(403,'Linha de ataque bloqueada por parede ou porta fechada.')
                # Verificação antecipada de alcance se os dados da arma estiverem
                # disponíveis no servidor. A Mesa verifica sempre no momento de executar.
                catalog=(STATE.get('library') or {}).get('items') or []
                definition=next((a for a in catalog if a.get('id')==weapon.get('itemId')),None)
                reach=combat_reach(definition or weapon if (definition or weapon.get('range') or weapon.get('attackStyle')) else None)
                if reach and combat_distance(scene,own,target)>reach[1]+.051:
                    fail(403,'Alvo fora do alcance da arma.')
            payload={'mapId':scene['mapId'],'sourceTokenId':own['id'],
                     'stackId':weapon_id,'target':target_id,
                     'rollMode':choice(d.get('rollMode'),('normal','advantage','disadvantage'),'normal')}
        elif name in ('move','dash','flight','teleport'):
            if not perms.get('map'):fail(403,'Mapa indisponível para este convite.')
            scene=STATE.get('scene') or {}
            if not scene.get('mapId'):fail(409,'O mestre precisa apresentar um mapa primeiro.')
            cid=p.get('characterId') or p['id']
            tid=safe_text(d.get('tokenId'),140)
            tok=next((t for t in scene.get('tokens',[])
                      if t.get('id')==tid and t.get('characterId')==cid),None)
            if not tok:fail(403,'Você só pode controlar o token do personagem selecionado.')
            rules=clean_movement_rules(scene.get('movementRules'))
            special=special_character(scene,cid)
            speed=effective_speed(snap,special)
            roundkey=movement_round_key(scene)
            used=movement_usage(scene,cid)
            warnings=[]
            if name=='dash':
                if not roundkey:fail(409,'Disparada só precisa ser registrada quando há rodada de combate.')
                if special['dashes']>=rules['dashLimit']:
                    warnings.append('limite de Disparadas nesta rodada')
                if warnings and rules['policy']=='strict':fail(403,', '.join(warnings)+'.')
                setting=rules['specialCosts']['dash']
                # Validar ação antes de alterar recursos; os custos só são cobrados em ação aceita.
                if setting['action']!='free' and roundkey and rules['economyEnabled']:
                    econ=action_economy(scene,cid)
                    if econ[setting['action']]>=1 and rules['policy']=='strict':
                        fail(403,'Ação indisponível nesta rodada.')
                paid=charge_resource(snap,setting,rules['policy'],warnings)
                economy_consume(scene,cid,setting['action'],warnings)
                special['dashes']=min(10,special['dashes']+1)
                budget=available_budget(snap,special)
                payload={'mapId':scene['mapId'],'tokenId':tid,'extraMeters':round(speed,2),
                         'dashes':special['dashes'],'remainingMeters':round(max(0,budget-used),2),
                         'warnings':warnings,'resourcePaid':paid,'actionCost':setting['action']}
            elif name=='flight':
                enable=bool(d.get('enabled'))
                if enable:
                    if not rules['allowFlight']:fail(403,'Voo desativado neste mapa.')
                    if flight_speed(snap)<=0:fail(409,'Cadastre a velocidade de voo na sua ficha antes de voar.')
                else:
                    if rules['terrainEnabled'] and any(z['kind']=='blocked' and terrain_at(z,float(tok['x']),float(tok['y'])) for z in rules['zones']):
                        if rules['policy']=='strict':fail(403,'Não é possível pousar em terreno intransponível.')
                        warnings.append('pouso em terreno intransponível')
                setting=rules['specialCosts']['flight']
                paid=None
                if enable and not special.get('flying'):
                    if setting['action']!='free' and roundkey and rules['economyEnabled']:
                        econ=action_economy(scene,cid)
                        if econ[setting['action']]>=1 and rules['policy']=='strict':
                            fail(403,'Ação indisponível nesta rodada.')
                    paid=charge_resource(snap,setting,rules['policy'],warnings)
                    economy_consume(scene,cid,setting['action'],warnings)
                special['flying']=enable
                payload={'mapId':scene['mapId'],'tokenId':tid,'flying':enable,
                         'resourcePaid':paid,'actionCost':setting['action'] if enable else 'free',
                         'speedMeters':round(effective_speed(snap,special),2),'warnings':warnings}
            elif name in ('move','teleport'):
                try:x,y=float(d.get('x')),float(d.get('y'))
                except (TypeError,ValueError):fail(422,'Posição inválida.')
                if not (math.isfinite(x) and math.isfinite(y) and 0<=x<=100 and 0<=y<=100):
                    fail(422,'O destino precisa estar dentro do mapa.')
                dist=combat_distance(scene,tok,{'x':x,'y':y})
                if name=='teleport':
                    if not rules['allowTeleport']:fail(403,'Teleporte desativado pelo mestre neste mapa.')
                    if dist>rules['teleportRange']+.02:warnings.append('fora do alcance do teleporte')
                    if roundkey and special['teleports']>=rules['teleportLimit']:
                        warnings.append('limite de teletransportes nesta rodada')
                    if rules['teleportRequiresSight'] and not live_position_visible(p,x,y):
                        warnings.append('destino não está visível')
                    if rules['terrainEnabled'] and not special.get('flying') and any(
                        z['kind']=='blocked' and terrain_at(z,x,y) for z in rules['zones']):
                        warnings.append('destino intransponível')
                    cost=0.0;result={'meters':dist,'cost':0.0,'obstacles':[]}
                else:
                    result=movement_result(scene,tok,{'x':x,'y':y},'flight' if special.get('flying') else 'ground')
                    cost=result['cost'];warnings.extend(result['obstacles'])
                    if roundkey and rules['limitCombat'] and cost+used>available_budget(snap,special)+.02:
                        warnings.append('deslocamento por rodada excedido')
                if warnings and rules['policy']=='strict':fail(403,'Ação impedida: '+', '.join(warnings)+'.')
                setting=rules['specialCosts']['teleport'] if name=='teleport' else None
                paid=None
                if setting:
                    if setting['action']!='free' and roundkey and rules['economyEnabled']:
                        econ=action_economy(scene,cid)
                        if econ[setting['action']]>=1 and rules['policy']=='strict':
                            fail(403,'Ação indisponível nesta rodada.')
                    paid=charge_resource(snap,setting,rules['policy'],warnings)
                    economy_consume(scene,cid,setting['action'],warnings)
                tok['x'],tok['y']=round(x,3),round(y,3)
                if name=='teleport' and roundkey:special['teleports']=min(20,special['teleports']+1)
                if name=='move' and roundkey and rules['limitCombat']:
                    STATE.setdefault('movementUsage',{'key':roundkey,'values':{}}).setdefault('values',{})[cid]=round(used+cost,3)
                payload={'mapId':scene['mapId'],'tokenId':tid,'x':tok['x'],'y':tok['y'],
                         'movementMode':'teleport' if name=='teleport' else ('flight' if special.get('flying') else 'ground'),
                         'travelMeters':round(result['meters'],2),'costMeters':round(cost,2),
                         'resourcePaid':paid,'actionCost':setting['action'] if setting else 'free',
                         'warnings':warnings,'spentMeters':round(used+(cost if name=='move' and roundkey and rules['limitCombat'] else 0),2),
                         'remainingMeters':round(max(0,available_budget(snap,special)-used-(cost if name=='move' and roundkey and rules['limitCombat'] else 0)),2) if roundkey else None,
                         'round':(scene.get('combat') or {}).get('round') if roundkey else None}
            # Nenhuma destas ações solicita aprovação; o evento é só espelhado na Mesa.

        elif name in ('create_item','create_ability','update_item','update_ability'):
            content=d.get('content')
            if not isinstance(content,dict):fail(422,'Cadastro inválido.')
            is_item=name.endswith('item')
            is_update=name.startswith('update_')
            existing=None
            if is_update:
                obj_id=safe_text(content.get('id'),140)
                existing=next((x for x in STATE['library']['items' if is_item else 'abilities'] if x.get('id')==obj_id),None)
                if not existing:fail(404,'Criação original não encontrada na biblioteca.')
                if existing.get('creatorPlayerId')!=p['id']:fail(403,'Somente o criador pode editar o original. Crie sua própria versão.')
            payload=(sanitize_item(content,p['id'],existing) if is_item else sanitize_ability(content,p['id'],existing))
            payload['id']=existing['id'] if existing else 'cr_'+new_token(10)
        elif name in ('take_item','learn'):
            catalog=STATE['library']['items' if name=='take_item' else 'abilities']
            item_id=safe_text(d.get('id'),140)
            if not any(x.get('id')==item_id for x in catalog): fail(403,'Criação indisponível na biblioteca compartilhada.')
            payload={'id':item_id}
        elif name == 'field':
            if not perms['editSheet']:
                fail(403, 'O mestre não autorizou edição da ficha.')
            field_id = safe_text(d.get('fieldId'), 120)
            if field_id not in sheet_fields(snap):
                fail(403, 'Campo não pertence à sua ficha.')
            payload = {'fieldId': field_id, 'value': safe_text(d.get('value'), 260)}
        elif name == 'hp':
            if not perms['resources']:
                fail(403, 'Alteração de PV não autorizada.')
            try:
                value = int(d.get('value'))
            except (ValueError, TypeError):
                fail(422, 'PV inválido.')
            if value < -99 or value > max(1, int(snap.get('maxHp') or 0)):
                fail(422, 'PV fora do limite da ficha.')
            payload = {'value': value}
        elif name in ('equip', 'use'):
            if not perms['inventory']:
                fail(403, 'Inventário bloqueado pelo mestre.')
            stack_id = safe_text(d.get('stackId'), 120)
            stack = next((x for x in snap.get('inventory', []) if x.get('id') == stack_id), None)
            if not stack:
                fail(403, 'Item não pertence ao inventário autorizado.')
            if name == 'equip' and stack.get('type') not in ('weapon', 'armor', 'shield', 'equipment'):
                fail(422, 'Esse objeto não pode ser equipado.')
            if name == 'use' and stack.get('type') not in ('consumable', 'weapon', 'item'):
                fail(422, 'Use apenas consumíveis ou solicite uma ação ao mestre.')
            payload = {'stackId': stack_id, 'target': safe_text(d.get('target'), 140)}
        elif name == 'ability':
            if not perms['abilities']:
                fail(403, 'Habilidades não autorizadas.')
            ability_id = safe_text(d.get('abilityId'), 120)
            if ability_id not in [s.get('id') for s in snap.get('abilities', [])]:
                fail(403, 'Habilidade indisponível.')
            ab=next((a for a in snap.get('abilities',[]) if a.get('id')==ability_id),{})
            payload = {'abilityId': ability_id, 'target': safe_text(d.get('target'), 120),
                'concentration': bool(ab.get('concentration',False)),
                'abilityName': safe_text(ab.get('name'),120)}
        elif name == 'roll':
            if not perms['dice']:
                fail(403, 'Rolagem de dados não autorizada.')
            payload = perform_roll(d.get('expression'))
            payload['public'] = bool(d.get('public', True))
        elif name == 'message':
            payload = {'message': safe_text(d.get('message'), 1200)}
            if not payload['message']:
                fail(422, 'Escreva uma mensagem.')
        else:
            fail(422, 'Ação desconhecida.')
        # V1.13: Ataque Extra reserva uma ação no primeiro ataque e aceita
        # ataques seguintes dentro do limite da ficha. ACK recusado restitui.
        if name in ('attack','ability','use'):
            scene=STATE.get('scene') or {}
            rules=clean_movement_rules(scene.get('movementRules'))
            if rules['economyEnabled'] and movement_round_key(scene):
                if name=='attack':
                    reserve_attack(scene,p.get('characterId') or p['id'],snap,payload)
                else:
                    kind='action'
                    if name=='ability':
                        ability=next((a for a in snap.get('abilities',[])
                            if a.get('id')==payload['abilityId']),None)
                        action_name=str((ability or {}).get('actionType') or 'action').casefold()
                        if 'reaç' in action_name or 'react' in action_name:kind='reaction'
                        elif 'bônus' in action_name or 'bonus' in action_name:kind='bonus'
                        elif 'livr' in action_name or 'free' in action_name:kind='free'
                    reserved=economy_consume(scene,p.get('characterId') or p['id'],kind,[])
                    payload['actionCost']=kind
                    payload['economyReserved']=bool(reserved)
                    payload['economyRound']=movement_round_key(scene)
        eid = new_token(10)
        event = {'id': eid, 'playerId': p['id'], 'characterId': p['characterId'],
                 'type': name, 'payload': payload, 'at': int(time.time())}
        STATE['actions'].append(event)
        # Dados são sorteados e publicados imediatamente no servidor, sem aguardar a janela do mestre.
        if name == 'roll':
            STATE.setdefault('activity', []).append({'id': eid, 'type':'roll',
                 'playerId':p['id'], 'playerName':p.get('name','Jogador'),
                 'characterId':p.get('characterId'), 'public':payload['public'],
                 'expression':payload['expression'], 'total':payload['total'],
                 'details':payload['details'], 'at':time.time()})
            STATE['activity'] = STATE['activity'][-150:]
        STATE['actions'] = STATE['actions'][-1000:]
        receipt = {'id': eid, 'type': name, 'status': 'aplicada' if name in ('roll','move','dash','flight','teleport') else 'pendente',
                   'summary': (f'{payload["expression"]} = {payload["total"]} ({payload["details"]})' if name == 'roll' else
                     ('%s: %.1f m, custo %.1f m%s' % ('Teleporte' if name=='teleport' else 'Movimento',payload['travelMeters'],payload['costMeters'],
                         (' · Aviso: '+', '.join(payload.get('warnings') or [])) if payload.get('warnings') else '')
                      if name in ('move','teleport') else
                      ('Disparada: +%.1f m de orçamento' % payload['extraMeters'] if name=='dash' else
                       ('Voo ativado' if payload.get('flying') else 'Voo encerrado') if name=='flight' else 'Sincronizando com a campanha'))),
                   'at': int(time.time())}
        p['receipts'] = ([receipt] + p.get('receipts', []))[:70]
        STATE['revision'] += 1
        save()
        return receipt

    def do_GET(self):
        try:
            with LOCK:
                self.get_inner()
        except APIError as exc:
            self.send_json(exc.status, {'error': exc.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            print('ERRO GET', repr(exc))
            self.send_json(500, {'error': 'Erro interno no servidor.'})

    def get_inner(self):
        path = urllib.parse.urlparse(self.path).path
        if path == '/':
            b = '<!doctype html><meta charset="utf-8"><title>Cronaris Jogador</title><body style="background:#151612;color:#eadbc1;font:18px system-ui;padding:50px;max-width:700px"><h1>Cronaris Jogador</h1><p>Solicite ao mestre um convite individual para entrar na campanha.</p><p>Este servidor está online na rede local.</p></body>'
            return self.send_bytes(200, b.encode(), 'text/html; charset=utf-8')
        if path == '/m':
            return self.send_bytes(200, MASTER_HTML.read_bytes(), 'text/html; charset=utf-8')
        if path.startswith('/j/'):
            tok = path[3:]
            if not any(secrets.compare_digest(tok, p.get('token', '')) for p in STATE['players'].values()):
                fail(404, 'Convite inválido.')
            return self.send_bytes(200, PLAYER_HTML.read_bytes(), 'text/html; charset=utf-8')
        if path.startswith('/api/host/chat-media/'):
            self.master()
            return self.chat_media(urllib.parse.unquote(path.rsplit('/',1)[-1]))
        if path.startswith('/api/player/chat-media/'):
            p=self.player()
            return self.chat_media(urllib.parse.unquote(path.rsplit('/',1)[-1]),p)
        if path == '/api/host/status':
            self.master()
            return self.send_json(200, {'ok': True, 'players': [{k: p[k] for k in ('id', 'name', 'characterId', 'permissions', 'token', 'characters')} |
                                                    {'concentration':copy.deepcopy(STATE.setdefault('concentrationV113',{}).get(str(p.get('characterId') or p['id']))),
                                                     'combatStatus':combat_summary(p),
                                                     'effects':effect_view(p.get('characterId') or p['id'])}
                                                 for p in STATE['players'].values()],
                                        'pending': len(STATE['actions']), 'activity':STATE.get('activity', [])[-65:], 'unreadMessages':sum(1 for e in STATE['actions'] if e.get('type')=='message'), 'revision': STATE['revision'], 'campaignId': STATE.get('campaign_id'), 'lanIp': ip_guess()})
        if path.startswith('/api/host/media/'):
            self.master()
            mid=urllib.parse.unquote(path.rsplit('/',1)[-1])
            meta=STATE['media'].get(mid)
            if not meta:fail(404,'Mídia não encontrada.')
            if not any(mid in q.get('ownedMedia',[]) for q in STATE['players'].values()):
                fail(403,'Mídia não foi enviada por jogador.')
            pathmedia=MEDIA_DIR/meta['hash']
            if not pathmedia.is_file():fail(404,'Arquivo ausente.')
            return self.send_bytes(200,pathmedia.read_bytes(),meta['mime'])
        if path == '/api/host/events':
            self.master()
            return self.send_json(200, {'events': STATE['actions'][:150]})
        if path == '/api/host/chats':
            self.master()
            return self.send_json(200, {'chats': [c for c in STATE.get('chats', [])[-200:] if c.get('scope')!='party']})
        if path == '/api/player/state':
            p = self.player()
            return self.send_json(200, {'playerId': p['id'], 'name': p['name'],
                                        'permissions': p['permissions'], 'snapshot': p.get('snapshot'),
                                        'concentration':copy.deepcopy(STATE.setdefault('concentrationV113',{}).get(str(p.get('characterId') or p['id']))),
                                        'effects':effect_view(p.get('characterId') or p['id'],True),
                                        'characters': [{'id':c,'name':(p.get('snapshots',{}).get(c) or {}).get('name','Personagem')} for c in p.get('characters',[])],
                                        'library': STATE['library'],
                                        'scene': vision_of_player(p) if p['permissions']['map'] else None,
                                        'receipts': p.get('receipts', [])[:40], 'rolls': [r for r in STATE.get('activity', [])[-75:] if r.get('public') or r.get('playerId')==p['id']], 'chat': [c for c in STATE.get('chats', [])[-200:] if c.get('scope','private')=='private' and c.get('playerId')==p['id']], 'generalChat':[c for c in STATE.get('chats', [])[-200:] if c.get('scope')=='general'],
                                        'peers':[{'id':other['id'],'name':other['name']} for other in STATE['players'].values() if other['id']!=p['id']],
                                        'partyChat':[c for c in STATE.get('chats', [])[-200:] if c.get('scope')=='party'
                                            and p['id'] in (c.get('playerId'),c.get('recipientId'))],
                                        'revision': STATE['revision']})
        if path.startswith('/api/player/media/'):
            p = self.player()
            asset_id = urllib.parse.unquote(path.rsplit('/', 1)[-1])
            if asset_id not in player_allowed_media(p):
                fail(403, 'Mídia não autorizada para este jogador.')
            meta = STATE['media'].get(asset_id)
            if not meta:
                fail(404, 'Mídia não publicada pelo mestre.')
            f = MEDIA_DIR / meta['hash']
            if not f.is_file():
                fail(404, 'Arquivo de mídia ausente.')
            return self.send_bytes(200, f.read_bytes(), meta['mime'])
        fail(404, 'Rota não encontrada.')

    def do_POST(self):
        try:
            with LOCK:
                self.post_inner()
        except APIError as exc:
            self.send_json(exc.status, {'error': exc.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            print('ERRO POST', repr(exc))
            self.send_json(500, {'error': 'Erro interno no servidor.'})

    def post_inner(self):
        path = urllib.parse.urlparse(self.path).path
        if path == '/api/player/action':
            p = self.player()
            return self.send_json(200, {'receipt': self.action(p, self.body())})
        if path == '/api/player/chat':
            p = self.player()
            d=self.body()
            return self.send_json(200, {'message': self.record_chat(p,d.get('message'),scope=d.get('scope','private'),image=d.get('image'),recipient_id=d.get('recipientId'))})
        if path == '/api/player/upload':
            p=self.player();d=self.body()
            if not p.get('snapshot'):fail(422,'Crie ou selecione seu personagem primeiro.')
            role=d.get('role')
            if role not in ('portrait','token'):fail(422,'Tipo de imagem inválido.')
            mime=d.get('mime');allowed=('image/png','image/jpeg','image/webp','image/gif')
            if mime not in allowed:fail(422,'Use PNG, JPEG, WebP ou GIF.')
            data=d.get('data')
            if not isinstance(data,str) or len(data)>5_800_000:fail(413,'Imagem acima de 4 MB.')
            try:raw=base64.b64decode(data,validate=True)
            except (ValueError,base64.binascii.Error):fail(422,'Arquivo de imagem inválido.')
            if len(raw)>4*1024*1024 or not raw:fail(413,'Imagem acima de 4 MB.')
            valid=(mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or \
                  (mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff')) or \
                  (mime=='image/gif' and raw[:6] in (b'GIF87a',b'GIF89a')) or \
                  (mime=='image/webp' and raw[:4]==b'RIFF' and raw[8:12]==b'WEBP')
            if not valid:fail(422,'Conteúdo não corresponde ao formato da imagem.')
            mid='cr_media_'+new_token(12).replace('-','').replace('_','')
            digest=hashlib.sha256(raw).hexdigest()
            (MEDIA_DIR/digest).write_bytes(raw)
            STATE['media'][mid]={'hash':digest,'mime':mime,'size':len(raw)}
            p.setdefault('ownedMedia',[]).append(mid)
            snap=p['snapshot'];key='portraitMediaId' if role=='portrait' else 'tokenMediaId'
            snap[key]=mid
            p.setdefault('snapshots',{})[p['characterId']]=snap
            eid=new_token(10)
            STATE['actions'].append({'id':eid,'playerId':p['id'],'characterId':p['characterId'],
                  'type':'profile_media','payload':{'role':role,'mediaId':mid,'mime':mime},'at':int(time.time())})
            STATE['actions']=STATE['actions'][-1000:]
            p['receipts']=([{'id':eid,'type':'profile_media','status':'pendente','summary':'Sincronizando imagem com o mestre','at':int(time.time())}]+p.get('receipts',[]))[:70]
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True,'mediaId':mid,'role':role})
        if path == '/api/player/select':
            p=self.player(); d=self.body()
            cid=safe_text(d.get('characterId'),150)
            if cid not in p.get('characters',[]): fail(403,'Você não controla esse personagem.')
            p['characterId']=cid
            p['snapshot']=p.get('snapshots',{}).get(cid)
            STATE['revision'] += 1
            save()
            return self.send_json(200,{'ok':True,'characterId':cid})
        self.master()
        d = self.body()
        if path == '/api/host/activity':
            # Resultado efetivamente calculado pela Mesa do Mestre: publicar aos participantes
            # somente o resumo liberado, sem enviar fichas ou estados secretos.
            event_id=safe_text(d.get('sourceEventId'),100)
            p=STATE['players'].get(safe_text(d.get('playerId'),100))
            if not p:fail(404,'Jogador não encontrado.')
            if not event_id or not any(e['id']==event_id and e['playerId']==p['id'] for e in STATE['actions']):
                fail(403,'Ação não pertence ao jogador.')
            uid='effect_'+event_id
            if any(a['id']==uid for a in STATE.get('activity',[])):
                return self.send_json(200, {'ok':True,'duplicate':True})
            try: total=int(d.get('total',0))
            except (TypeError,ValueError):fail(422,'Valor de rolagem inválido.')
            record={'id':uid,'type':'roll','activityType': 'ability', 'playerId':p['id'],
                    'playerName':p['name'],'characterId':p.get('characterId'),
                    'public':bool(d.get('public',True)), 'expression':safe_text(d.get('expression'),160),
                    'total':total,'details':safe_text(d.get('details'),600),'at':time.time()}
            STATE.setdefault('activity',[]).append(record)
            STATE['activity']=STATE['activity'][-150:]
            STATE['revision']+=1;save()
            return self.send_json(200, {'ok':True})
        if path == '/api/host/chat':
            scope='general' if d.get('scope')=='general' else 'private'
            p=STATE['players'].get(safe_text(d.get('playerId'))) if scope=='private' else None
            if scope=='private' and not p:fail(404,'Jogador não encontrado.')
            return self.send_json(200, {'message': self.record_chat(p,d.get('message'),'master',scope,d.get('image'))})
        if path == '/api/host/bind':
            cid = safe_text(d.get('campaignId'), 150)
            if not cid:
                fail(422, 'Selecione uma campanha no mestre.')
            if STATE.get('campaign_id') not in (None, cid) and STATE['players']:
                fail(409, 'Servidor vinculado a outra campanha com jogadores. Revogue os convites dessa campanha primeiro.')
            STATE['campaign_id'] = cid
            save()
            return self.send_json(200, {'ok': True, 'campaignId': cid})
        if path == '/api/host/pair':
            name = safe_text(d.get('name'), 100)
            cid = safe_text(d.get('characterId'), 150)
            if not name:
                fail(422, 'Informe o nome do jogador.')
            if len(STATE['players']) >= 30:
                fail(422, 'Limite de 30 jogadores por servidor.')
            p = {'id': new_token(10), 'name': name, 'characterId': cid, 'token': new_token(),
                 'permissions': allowed_permissions(d.get('permissions')), 'snapshot': None, 'receipts': [],
                 'characters': [cid] if cid else [], 'snapshots': {}}
            STATE['players'][p['id']] = p
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'player': {k: p[k] for k in ('id', 'name', 'characterId', 'token', 'permissions', 'characters')}})
        if path == '/api/host/permissions':
            p = STATE['players'].get(safe_text(d.get('playerId')))
            if not p:
                fail(404, 'Jogador não encontrado.')
            p['permissions'] = allowed_permissions(d.get('permissions'))
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'permissions': p['permissions']})
        if path == '/api/host/remove':
            pid = safe_text(d.get('playerId'))
            if pid not in STATE['players']:
                fail(404, 'Jogador inexistente.')
            del STATE['players'][pid]
            STATE['actions'] = [a for a in STATE['actions'] if a['playerId'] != pid]
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'ok': True})
        if path == '/api/host/effects/apply':
            cid=safe_text(d.get('characterId'),150)
            if not cid or not any(cid in p.get('characters',[]) or p.get('characterId')==cid
                                  for p in STATE['players'].values()):
                fail(404,'Personagem não vinculado à Mesa Conectada.')
            name=safe_text(d.get('name'),70)
            if not name or any(ord(ch)<32 for ch in name):fail(422,'Informe o nome do efeito.')
            remaining=as_int(d.get('turns'),0,0,99)
            visible=bool(d.get('visible',True))
            note=safe_text(d.get('note'),180)
            entries=STATE.setdefault('effectsV114',{}).setdefault(cid,[])
            # Reaplicar uma mesma condição atualiza a duração, sem duplicar a ficha.
            previous=next((e for e in entries if e['name'].casefold()==name.casefold()),None)
            record=previous if previous else {}
            if not previous and len(entries)>=30:fail(422,'Limite de 30 efeitos por personagem.')
            record.update({'id':record.get('id') or 'eff_'+new_token(9), 'name':name,
                'remaining':remaining,'visible':visible,'note':note,
                'lastTurnSignature':effect_turn_signature(STATE.get('scene'))})
            if not previous:entries.append(record)
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True,'effect':effect_view(cid)})
        if path == '/api/host/effects/remove':
            cid=safe_text(d.get('characterId'),150)
            effect_id=safe_text(d.get('effectId'),120)
            if not cid or not any(cid in p.get('characters',[]) or p.get('characterId')==cid
                                  for p in STATE['players'].values()):
                fail(404,'Personagem não vinculado à Mesa Conectada.')
            entries=STATE.setdefault('effectsV114',{}).get(cid,[])
            item=next((e for e in entries if e.get('id')==effect_id),None)
            if not item:fail(404,'Efeito não encontrado.')
            entries.remove(item)
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True})
        if path == '/api/host/concentration/end':
            cid=safe_text(d.get('characterId'),150)
            if not cid or not any(cid in p.get('characters',[]) or p.get('characterId')==cid for p in STATE['players'].values()):
                fail(404,'Personagem não vinculado a esta campanha.')
            if cid not in STATE.setdefault('concentrationV113',{}):
                fail(409,'O personagem não está concentrando uma magia.')
            STATE['concentrationV113'].pop(cid,None)
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True})
        if path == '/api/host/publish':
            snapshots = d.get('snapshots')
            if not isinstance(snapshots, dict):
                fail(422, 'Dados dos jogadores inválidos.')
            # Nunca substituir uma ficha cuja edição/criação ainda aguarda
            # processamento no mestre. Isso impede perda silenciosa após reconexão.
            pending_profile={e['playerId'] for e in STATE.get('actions',[])
                             if (e.get('type') in ('create_character','profile_update','profile_media')
                                 or (e.get('type') in ('dash','flight','teleport')
                                     and (e.get('payload') or {}).get('resourcePaid')))}
            for pkey, pval in STATE['players'].items():
                if pkey not in snapshots and pkey not in pending_profile:
                    pval['snapshot'] = None
            for pid, snap in snapshots.items():
                p = STATE['players'].get(pid)
                if not p or not isinstance(snap, dict) or pid in pending_profile:
                    continue
                if snap.get('characterId') != p['characterId']:
                    fail(403, 'A ficha publicada não pertence ao jogador associado.')
                # O mestre publica APENAS a ficha explicitamente autorizada; nunca a campanha inteira.
                if len(json.dumps(snap, ensure_ascii=False)) > 500_000:
                    fail(413, 'Ficha muito grande. Reduza textos extensos.')
                concentration_damage(snap['characterId'],p.get('snapshot'),snap)
                p['snapshot'] = snap
                p.setdefault('snapshots',{})[snap['characterId']] = snap
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'ok': True, 'revision': STATE['revision']})
        if path == '/api/host/scene':
            scene = d.get('scene')
            if scene is not None and not isinstance(scene, dict):
                fail(422, 'Cena inválida.')
            if scene and len(json.dumps(scene, ensure_ascii=False)) > 5_000_000:
                fail(413, 'Cena excede tamanho máximo.')
            if scene is not None:
                scene['visionRules']=clean_vision_rules(scene.get('visionRules'))
                apply_object_obstacles(scene)
                scene.pop('objectColliders',None)  # nunca envia metadados de objetos secretos
                scene['combatRules']=clean_combat_rules(scene.get('combatRules'))
                if scene.get('movementRules') is not None:scene['movementRules']=clean_movement_rules(scene.get('movementRules'))
                # Cobertura é informação exclusivamente definida pelo mestre.
                for token in scene.get('tokens',[]):
                    if not isinstance(token,dict):continue
                    token['cr17Cover']=choice(token.get('cr17Cover'),
                        ('none','half','threequarters','full'),'none')
                scene['actionLock']=bool(scene.get('actionLock',False))
            if isinstance(scene,dict) and isinstance(STATE.get('scene'),dict) and scene.get('mapId')==STATE['scene'].get('mapId'):
                for ev in STATE.get('actions',[]):
                    if ev.get('type') not in ('spawn','move','teleport'):continue
                    pl=ev.get('payload') or {}
                    if pl.get('mapId')!=scene.get('mapId'):continue
                    token_id=pl.get('tokenId')
                    current=next((t for t in STATE['scene'].get('tokens',[]) if t.get('id')==token_id),None)
                    if not current:continue
                    incoming=next((t for t in scene.get('tokens',[]) if t.get('id')==token_id),None)
                    # A lista da cena enviada pelo mestre é autoritativa: se o token
                    # foi removido, não o ressuscitar por uma ação pendente.
                    if incoming is not None:
                        incoming['x'],incoming['y']=current.get('x'),current.get('y')
            # V1.19: token removido pelo Mestre não pode reaparecer por conta do jogador.
            previous_scene=STATE.get('scene') or {}
            old_scene_id=previous_scene.get('mapId')
            if isinstance(scene,dict):
                present={t.get('characterId') for t in scene.get('tokens',[]) if isinstance(t,dict) and t.get('characterId')}
                earlier={t.get('characterId') for t in previous_scene.get('tokens',[]) if isinstance(t,dict) and t.get('characterId')}
                removal=STATE.get('removedTokensV119') or {}
                kept=set(removal.get('characterIds',[])) if old_scene_id==scene.get('mapId') and removal.get('mapId')==scene.get('mapId') else set()
                newly_removed=(earlier-present) if old_scene_id==scene.get('mapId') else set()
                STATE['removedTokensV119']={'mapId':scene.get('mapId'),'characterIds':sorted((kept|newly_removed)-present)}
            elif scene is None:
                STATE['removedTokensV119']={'mapId':'','characterIds':[]}

            if isinstance(scene,dict):
                advance_effects(STATE.get('scene'),scene)
            STATE['scene'] = scene
            if scene is None or (scene.get('mapId')!=old_scene_id):
                STATE['movementSpecial']={'mapId':scene.get('mapId','') if scene else '', 'characters':{}}
            if scene is None:STATE['movementUsage']={'key':'','values':{}}
            elif movement_round_key(scene)!=STATE.setdefault('movementUsage',{'key':'','values':{}}).get('key'):
                STATE['movementUsage']={'key':movement_round_key(scene),'values':{}}
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'ok': True})
        if path == '/api/host/movement/reset':
            scene=STATE.get('scene') or {}
            if not scene.get('mapId'):fail(409,'Apresente um mapa antes de reiniciar deslocamentos.')
            mid=safe_text(d.get('mapId'),140)
            if mid and mid!=scene.get('mapId'):fail(409,'Outro mapa está apresentado.')
            STATE['movementUsage']={'key':movement_round_key(scene),'values':{}}
            STATE['actionEconomy']={'key':movement_round_key(scene),'characters':{}}
            STATE['combatV113']={'key':movement_round_key(scene),'characters':{}}
            for record in STATE.setdefault('movementSpecial',{'mapId':scene.get('mapId'),'characters':{}}).get('characters',{}).values():
                record['dashes']=0;record['teleports']=0
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True})
        if path == '/api/host/vision/reset':
            map_id=safe_text(d.get('mapId'),140)
            if not map_id:fail(422,'Informe o mapa cuja exploração será reiniciada.')
            for item in STATE['players'].values():
                memory=item.setdefault('visionMemory',{})
                for key in list(memory):
                    if key.startswith(map_id+':'):memory.pop(key,None)
            memory=STATE.setdefault('sharedExplored',{})
            for key in list(memory):
                if key.startswith(map_id+':'):memory.pop(key,None)
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True})
        if path == '/api/host/lock':
            locked=bool(d.get('locked',False))
            if not isinstance(STATE.get('scene'),dict):fail(409,'Publique um mapa antes de congelar ações.')
            if safe_text(d.get('mapId'),140) and STATE['scene'].get('mapId')!=safe_text(d.get('mapId'),140):
                fail(409,'Outro mapa está apresentado. Abra ou publique o mapa ao vivo antes de alterar o bloqueio.')
            STATE['scene']['actionLock']=locked
            STATE['revision']+=1;save()
            return self.send_json(200,{'ok':True,'locked':locked})
        if path == '/api/host/library':
            lib=d.get('library')
            if not isinstance(lib,dict): fail(422,'Biblioteca inválida.')
            STATE['library']={'items':[x for x in lib.get('items',[]) if isinstance(x,dict)][:500],
                              'abilities':[x for x in lib.get('abilities',[]) if isinstance(x,dict)][:500]}
            STATE['revision']+=1
            save()
            return self.send_json(200,{'ok':True})
        if path == '/api/host/media':
            asset_id = safe_text(d.get('id'), 140)
            mime = safe_text(d.get('mime'), 80)
            if not asset_id or mime not in ('image/png', 'image/jpeg', 'image/webp', 'image/gif',
                                            'video/mp4', 'video/webm', 'application/pdf'):
                fail(422, 'Mídia inválida ou formato não suportado.')
            try:
                binary = base64.b64decode(d.get('data', ''), validate=True)
            except (ValueError, TypeError):
                fail(422, 'Mídia inválida.')
            if len(binary) > 23 * 1024 * 1024:
                fail(413, 'Arquivo acima de 23 MB. Reduza o arquivo para compartilhar pela rede.')
            digest = hashlib.sha256(binary).hexdigest()
            (MEDIA_DIR / digest).write_bytes(binary)
            STATE['media'][asset_id] = {'hash': digest, 'mime': mime, 'size': len(binary)}
            save()
            return self.send_json(200, {'ok': True, 'size': len(binary)})
        if path == '/api/host/ack':
            acks = d.get('acks', [])
            if not isinstance(acks, list):
                fail(422, 'Respostas inválidas.')
            for ack in acks[:150]:
                event = next((e for e in STATE['actions'] if e['id'] == ack.get('id')), None)
                if not event:
                    continue
                p = STATE['players'].get(event['playerId'])
                payload=event.get('payload') or {}
                if not ack.get('ok') and event.get('type')=='attack' and payload.get('attackRound'):
                    rollback_attack(STATE.get('scene') or {}, event.get('characterId') or event['playerId'], payload)
                if ack.get('ok') and event.get('type')=='ability' and payload.get('concentration'):
                    cid=str(event.get('characterId') or event['playerId'])
                    STATE.setdefault('concentrationV113',{})[cid]={
                        'abilityId':payload.get('abilityId'),'name':payload.get('abilityName') or 'Magia',
                        'started':int(time.time()),'pending':[]}
                if not ack.get('ok') and event.get('payload',{}).get('economyReserved'):
                    econ_scene=STATE.get('scene') or {}
                    if movement_round_key(econ_scene)==event.get('payload',{}).get('economyRound'):
                        economy_restore(econ_scene,event.get('characterId') or event['playerId'],
                                       event['payload'].get('actionCost'))
                if p:
                    for r in p.get('receipts', []):
                        if r['id'] == event['id']:
                            # Não alterar o resultado do dado já lançado e mostrado ao grupo.
                            if r.get('type') != 'roll':
                                r['status'] = 'aplicada' if ack.get('ok') else 'recusada'
                                r['summary'] = safe_text(ack.get('message') or r.get('summary'), 300)
                STATE['actions'].remove(event)
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'ok': True})
        if path == '/api/host/notice':
            p = STATE['players'].get(safe_text(d.get('playerId')))
            if not p:
                fail(404, 'Jogador desconhecido.')
            msg = safe_text(d.get('message'), 1000)
            if msg:
                p['receipts'] = ([{'id': new_token(8), 'type': 'notice', 'status': 'aplicada',
                                   'summary': msg, 'at': int(time.time())}] + p.get('receipts', []))[:70]
            STATE['revision'] += 1
            save()
            return self.send_json(200, {'ok': True})
        fail(404, 'Rota não encontrada.')


def ip_guess():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('10.255.255.255', 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return 'IP-DO-MESTRE'


def main():
    a = argparse.ArgumentParser(description='Servidor Cronaris')
    a.add_argument('--host', default='0.0.0.0', help='Interface LAN (padrão: todas as interfaces)')
    a.add_argument('--port', type=int, default=8765)
    opts = a.parse_args()
    server = ThreadingHTTPServer((opts.host, opts.port), Handler)
    print('\n' + '='*64)
    print(' CRONARIS · SERVIDOR DE MESA LAN')
    print('='*64)
    print(' Mestre: http://localhost:'+str(opts.port)+'/m')
    print(' Ou abra o arquivo CRONARIS_MESTRE.html no navegador')
    print(' Endereço do servidor no mestre: http://localhost:'+str(opts.port))
    print(' Endereço para os jogadores:       http://'+ip_guess()+':'+str(opts.port))
    print(' CHAVE DO MESTRE (não compartilhar):')
    print(' '+STATE['master_key'])
    print(' Os convites individuais são criados no painel do mestre.')
    print('\n AVISO: somente LAN/VPN privada, NÃO abrir porta na internet.')
    print(' Para encerrar: Ctrl+C. Dados persistidos em '+str(DATA))
    print('='*64+'\n', flush=True)
    try:
        server.serve_forever(poll_interval=.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
