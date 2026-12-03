import unittest
from all_private import approved_candidates, scoped_candidates, incoming_candidates
from reply_engine import decide_reply, SYSTEM_NOTICES
from prompts import pending_text_turn

class IncidentGuards(unittest.TestCase):
    def test_reply_all_mode_still_excludes_groups(self):
        rows=[{'title':'stranger','private_candidate':True},
            {'title':'group','private_candidate':True,'group_or_system':True}]
        cfg={'reply':{'scope':'all_incoming_private'}}
        self.assertEqual([r['title'] for r in scoped_candidates(rows,cfg,{'contacts':{}})],['stranger'])
    def test_old_read_conversation_does_not_trigger(self):
        registry={'contacts':{}}
        row={'title':'old','preview':'historic text','has_unread':False}
        self.assertEqual(incoming_candidates([row],registry),[])
        self.assertEqual(incoming_candidates([row],registry),[])
    def test_first_unread_and_changed_preview_trigger_inspection(self):
        registry={'contacts':{}}
        row={'title':'new','preview':'hi','has_unread':True}
        self.assertEqual(len(incoming_candidates([row],registry)),1)
        registry['pending_contacts']=[]
        self.assertEqual(incoming_candidates([{**row,'has_unread':False}],registry),[])
        self.assertEqual(len(incoming_candidates([{**row,'has_unread':False,'preview':'another message'}],registry)),1)
    def test_system_notices_never_trigger_reply(self):
        for text in SYSTEM_NOTICES:
            with self.subTest(text=text):
                result = decide_reply(friend='test', messages=[{'text':text,'from_me':False,'kind':'text'}],
                    friend_state={}, reply_cfg={})
                self.assertEqual(result.action, 'nothing')
    def test_non_bubble_text_never_triggers_reply(self):
        result = decide_reply(friend='test', messages=[{'text':'arbitrary UI notice','from_me':False,'kind':'system'}],
            friend_state={}, reply_cfg={})
        self.assertEqual(result.action, 'nothing')
    def test_new_contact_is_not_auto_enrolled(self):
        rows=[{'title':'known','private_candidate':True}, {'title':'new','private_candidate':True}]
        registry={'contacts':{'known':{'douyin_id':'1'},'new':{'douyin_id':'2'}}}
        cfg={'whitelist':{'friends':[{'name':'known','douyin_id':'1'}]}}
        self.assertEqual([r['title'] for r in approved_candidates(rows,cfg,registry)],['known'])
        registry['contacts']['known']['douyin_id']='changed'
        self.assertEqual(approved_candidates(rows,cfg,registry),[])
    def test_notice_not_merged_as_speech(self):
        messages=[{'text':'hello','kind':'text','from_me':False},
            {'text':SYSTEM_NOTICES[0],'kind':'text','from_me':False}]
        _, text, count=pending_text_turn(messages)
        self.assertEqual(text,'hello')
        self.assertEqual(count,1)

if __name__=='__main__':
    unittest.main()
