import os, sys, socket, threading, struct
sys.path.insert(0, sys.argv[1])
os.environ.update(HM_TEMPLATES_DIR=os.path.join(os.path.dirname(os.path.abspath(__file__)),'grpc'), HM_GRPC_DESCRIPTOR_SET_PATHS='demo.pb', HM_LOG_LEVEL=os.environ.get('LL','info'))
import hmock, grpcserver
d = os.environ['HM_TEMPLATES_DIR']
hmock.STATE['dir'] = d
hmock.STATE['fs_items'] = hmock.collect_fs_items(d)
ms, t, defs = hmock.build_mocks(hmock.STATE['fs_items'], d)
hmock.STATE['mocks'] = ms
grpcserver.configure_descriptors(d)
sys.path.insert(0, d); import demo_pb2, h2.connection, h2.config, h2.events

def call(path, msg, meta=()):
    a, b = socket.socketpair()
    threading.Thread(target=grpcserver.Connection(b, d).run, daemon=True).start()
    c = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding='utf-8'))
    c.initiate_connection(); a.sendall(c.data_to_send())
    sid = c.get_next_available_stream_id()
    c.send_headers(sid, [(':method','POST'),(':scheme','http'),(':path',path),(':authority','x'),('content-type','application/grpc'),('te','trailers')]+list(meta))
    body = msg.SerializeToString(); data = struct.pack('>BI',0,len(body))+body
    while data:
        n = min(c.local_flow_control_window(sid), c.max_outbound_frame_size, len(data))
        if n>0:
            c.send_data(sid, data[:n]); data = data[n:]
        a.sendall(c.data_to_send())
        if data and n<=0:
            for ev in c.receive_data(a.recv(65535)): pass
            a.sendall(c.data_to_send())
    c.end_stream(sid); a.sendall(c.data_to_send())
    hdrs, trl, buf = None, None, b''
    while trl is None:
        for ev in c.receive_data(a.recv(65535)):
            if isinstance(ev, h2.events.ResponseReceived): hdrs = ev.headers
            elif isinstance(ev, h2.events.DataReceived):
                buf += ev.data; c.acknowledge_received_data(ev.flow_controlled_length, sid)
            elif isinstance(ev, h2.events.TrailersReceived): trl = ev.headers
            elif isinstance(ev, h2.events.StreamEnded) and trl is None: trl = hdrs
        a.sendall(c.data_to_send())
    a.close()
    r = None
    if buf:
        r = demo_pb2.HelloReply.FromString(buf[5:])
    return hdrs, trl, r

import faulthandler; faulthandler.dump_traceback_later(8, exit=True)
for name in ['bob', 'al']:
    print(call('/demo.v1.Greeter/SayHello', demo_pb2.HelloRequest(name=name, count=3), [('x-id','42')]))
h, t, r = call('/demo.v1.Greeter/SayHello', demo_pb2.HelloRequest(name='y'*300000))
print('big', t, len(r.message))
print(call('/demo.v1.Greeter/Other', demo_pb2.HelloRequest(name='x')))
