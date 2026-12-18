import os, sys, unittest
os.environ.update(DENSE='0', MEDIA_RETRIES='0', ASK_ENGINE='desk')
sys.path.insert(0, os.path.abspath('app'))
from unittest.mock import patch
import app as A
import desk
from fastapi.testclient import TestClient
class Application(unittest.TestCase):
 def setUp(self): A.RATE.clear(); desk.CONV.clear(); self.client=TestClient(A.app)
 def payload(self): return {'question':'hello','user':{'id':'attacker','role':'claims_manager'}}
 def test_SEC03(self): self.assertEqual(self.client.post('/ask',json=self.payload()).status_code,401)
 def test_SEC04(self): self.assertEqual(desk.INDEX.claim_file('CL-26-0004802','customer','attacker'),[])
 def test_SEC08(self): self.assertNotIn('9876543210',desk.scrub_reply({'answer':'Call 9876543210','sources':[]},'claims_executive')['answer'])
 def test_SEC09(self): self.assertNotIn('9876543210',str(desk.scrub_reply({'answer':'','value':{'phone':9876543210},'sources':[]},'claims_executive')['value']))
 def test_amount(self): self.assertEqual(desk.scrub_reply({'answer':'₹35,970','value':35970,'sources':[]},'customer')['value'],35970)
 def test_input(self):
  p=self.payload();p['question']='x'*8001
  self.assertEqual(self.client.post('/ask',json=p).status_code,422)
 def test_rate(self):
  with patch.dict(os.environ,REQUESTS_PER_MINUTE='1'):
   self.client.post('/ask',json=self.payload());self.assertEqual(self.client.post('/ask',json=self.payload()).status_code,429)
 def test_eval_isolation(self):
  p=self.payload();p['APP_MODE']='evaluation'
  self.assertEqual(self.client.post('/ask',json=p,headers={'APP_MODE':'evaluation'}).status_code,401)
 def test_expired(self):
  with patch('app.time.time',return_value=1): token=A._sign('ST-003')
  self.client.cookies.set(A.COOKIE,token)
  self.assertEqual(self.client.get('/api/me').status_code,401)
 def test_malformed(self):
  with patch('desk.llm.complete',return_value='internal garbage'):
   self.assertEqual(desk.llm_answer('hi',[],desk.User(id='x',role='customer'))['value'],'not_found')


class Ownership(unittest.TestCase):
 def test_owner_and_staff(self):
  claim=desk.DATABASE.one('select claim_no from claims')['claim_no']; owner=desk.DATABASE.owner_of_claim(claim)['customer_id']
  self.assertEqual(desk.can_see_claim(desk.User(id=owner,role='customer'),claim)[0],True)
  self.assertTrue(desk.can_see_claim(desk.User(id='staff',role='claims_manager'),claim)[0])
 def test_third_party_scope(self):
  chunk={'text':'Signed: I authorize Test Person for claim status and payable amount', 'meta':{'doc_type':'authorisation_letter'},'file':'letter','locator':'1'}
  with patch.object(desk.DATABASE,'owner_of_claim',return_value={'customer_id':'other'}), patch.object(desk.DATABASE,'customer',return_value={'full_name':'Test Person'}), patch.object(desk.INDEX,'claim_file',return_value=[chunk]):
   self.assertEqual(desk.can_see_claim(desk.User(id='third',role='customer'),'claim')[0],'authorised')
 def test_cross_user_memory(self):
  desk.CONV.clear()
  desk.route(desk.Ask(question='hello',user=desk.User(id='one',role='customer'),conversation_id='same'))
  desk.route(desk.Ask(question='hello',user=desk.User(id='two',role='customer'),conversation_id='same'))
  self.assertEqual(len(desk.CONV),2)
 def test_memory_expiry(self):
  desk.CONV[('old','customer','x')]={'_seen':-100000}
  desk.route(desk.Ask(question='hello',user=desk.User(id='one',role='customer')))
  self.assertNotIn(('old','customer','x'),desk.CONV)

if __name__=="__main__": unittest.main()
