"""MCP stdio for Codex. Stdout is reserved for newline-delimited JSON-RPC."""
import sys
import json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).absolute().parent))
from model_service import Service, TOOLS, strict_object

VERSIONS = ('2024-11-05','2025-03-26','2025-06-18','2025-11-25','2026-07-28')
INFO = {'name':'local-misumi-step','version':'0.1.0'}
OUTPUT = {'type':'object', 'required':['status','message','verified'],
          'properties':{'status':{'type':'string'},'message':{'type':'string'},
                        'verified':{'type':'boolean'}},'additionalProperties':True}


def catalog():
    for name, (key, description) in TOOLS.items():
        yield {'name':name, 'description':description,
               'inputSchema':{'type':'object','properties':{
                   key:{'type':'string','description':'完整型号，例如 MCSLC32-9.53-9.53'}},
                   'required':[key],'additionalProperties':False},
               'outputSchema':OUTPUT,
               'annotations':{'readOnlyHint':True,'destructiveHint':False,'openWorldHint':False}}


def respond(request_id, result=None, error=None):
    packet={'jsonrpc':'2.0','id':request_id}
    if error is not None:
        packet['error']={'code':error[0],'message':error[1]}
    else:
        packet['result']=result
    sys.stdout.buffer.write(json.dumps(packet,ensure_ascii=False,allow_nan=False,
                                      separators=(',',':')).encode('utf-8')+b'\n')
    sys.stdout.buffer.flush()


def process(svc, packet):
    if not isinstance(packet,dict) or packet.get('jsonrpc')!='2.0' or type(packet.get('method')) is not str:
        return respond(None,error=(-32600,'Invalid request'))
    if 'id' not in packet:
        return
    ident = packet['id']
    method = packet['method']
    params = packet.get('params',{})
    if type(ident) not in (int,str):
        return respond(None,error=(-32600,'Invalid request id'))
    if not isinstance(params,dict):
        return respond(ident,error=(-32602,'Invalid params'))
    if method=='initialize':
        v = params.get('protocolVersion')
        respond(ident,{'protocolVersion':v if v in VERSIONS else '2025-11-25',
                       'capabilities':{'tools':{'listChanged':False}},'serverInfo':INFO})
    elif method=='ping':
        respond(ident,{})
    elif method=='tools/list':
        svc.log({'event':'tools/list','tools':list(TOOLS)})
        respond(ident,{'tools':list(catalog())})
    elif method=='tools/call':
        name=params.get('name')
        if type(name) is not str or name not in TOOLS:
            return respond(ident,error=(-32602,'Unknown tool'))
        data=svc.run(name,params.get('arguments',{}))
        payload={'content':[{'type':'text','text':json.dumps(data,ensure_ascii=False,allow_nan=False)}],
                 'structuredContent':data,'isError':data['status'] not in ('FOUND','INSPECTED','PASS')}
        metadata=params.get('_meta',{})
        if isinstance(metadata,dict) and metadata.get('io.modelcontextprotocol/protocolVersion')=='2026-07-28':
            payload['resultType']='complete'
        respond(ident,payload)
    else:
        respond(ident,error=(-32601,'Method not found'))


def main():
    svc=Service()
    try:
        for line in sys.stdin.buffer:
            try:
                packet=json.loads(line.decode('utf-8-sig'),object_pairs_hook=strict_object)
            except (ValueError,RecursionError):
                respond(None,error=(-32700,'Parse error'))
                continue
            try:
                process(svc,packet)
            except (BrokenPipeError,KeyboardInterrupt):
                break
            except Exception:
                if isinstance(packet,dict) and 'id' in packet:
                    respond(packet['id'],error=(-32603,'Local service error'))
    finally:
        svc.engine.close()


if __name__=='__main__':
    main()
