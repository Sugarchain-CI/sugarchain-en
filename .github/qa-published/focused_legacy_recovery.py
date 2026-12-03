"""Focused synthetic encrypted BDB recovery. Factory supplies owned nodes only."""
from decimal import Decimal
from pathlib import Path
import secrets,shutil

def run(output,report,fixture,legacy,start_node,api,expected_label='INTENTIONALLY PUBLIC TEST KEY'):
    value,source=legacy;output=Path(output);nodes=[];miner=None;mine_count=0
    api.require(value.get('encrypted') is True,'Encrypted fixture required')
    api.require(api.sha(source)==value['wallet_sha256'],'Original fixture hash mismatch')
    def start(label,optin=False):
        n=start_node(label,optin);nodes.append(n)
        api.require(n.qa_walletcrosschain is optin,'Factory policy does not match explicit case scope')
        api.require(any(str(x)=='-walletcrosschain=1' for x in n.qa_launch_args)==optin,'Actual owned launch flags differ from policy scope')
        n.wait(lambda:n.rpc('getbestblockhash')==fixture['tip'])
        return n
    def copy(n,name):
        d=n.directory/'wallets'/name;d.mkdir();shutil.copyfile(source,d/'wallet.dat')
        api.require(api.sha(d/'wallet.dat')==value['wallet_sha256'],'Owned input copy hash mismatch')
    def mine(expected_tx,node):
        nonlocal mine_count
        api.require(mine_count<3,'Focused mining budget exhausted')
        miner.wait(lambda:expected_tx in miner.rpc('getrawmempool'))
        block=miner.rpc('generatetoaddress',[1,fixture['funding_address'],250000])
        api.require(len(block)==1,'Focused mining maxtries exhausted')
        mine_count+=1;node.wait(lambda:node.rpc('getbestblockhash')==block[0])
    try:
        miner=start('miner-default',False)
        miner.rpc('createwallet',{'wallet_name':'F','load_on_startup':False})
        imported=miner.rpc('importdescriptors',[[{'desc':fixture['funding_descriptor'],'timestamp':0}]],'F')
        api.require(all(x['success'] for x in imported),'Synthetic F key import failed')
        probe=start('wrong-passphrase-optin',True);copy(probe,'wrong-passphrase-probe')
        with report.case('explicit-optin-wrong-passphrase-rejection') as row:
            try:probe.rpc('migratewallet',{'wallet_name':'wrong-passphrase-probe','passphrase':value['passphrase']+'-incorrect'})
            except api.RpcFailure as e:
                api.require('passphrase' in e.message.lower() or 'decrypt' in e.message.lower(),'Rejected for an unexpected reason')
                row.update(code=e.code,scope='Dedicated opted-in disposable node, incorrect passphrase')
            else:raise AssertionError('Incorrect legacy passphrase unexpectedly succeeded')
            api.require(api.sha(source)==value['wallet_sha256'],'Original fixture modified')
        probe.stop()
        target=start('migration-optin',True);name='legacy-encrypted-recovery';copy(target,name)
        miner.rpc('addnode',[f'127.0.0.1:{target.p2pport}','onetry']);target.wait(lambda:target.rpc('getconnectioncount')>0)
        with report.case('explicit-optin-funded-encrypted-migration') as row:
            funding=miner.rpc('sendtoaddress',{'address':value['funding_address'],'amount':1,'fee_rate':2},'F');mine(funding,target)
            migrated=target.rpc('migratewallet',{'wallet_name':name,'passphrase':value['passphrase']})
            target.rpc('walletpassphrase',[value['passphrase'],300],name)
            api.require(api.sha(source)==value['wallet_sha256'],'Original encrypted fixture changed')
            api.require(api.sha(Path(migrated['backup_path']))==value['wallet_sha256'],'Migration legacy backup bytes differ')
            target.rpc('rescanblockchain',[0],name);api.require(api.balance(target,name)==Decimal(1),'Migrated funded balance mismatch')
            info=target.rpc('getaddressinfo',[value['message_address']],name)
            labels=[x.get('name') if isinstance(x,dict) else x for x in info['labels']]
            api.require(expected_label in labels,'Known genuine-generator address-book label not preserved')
            target.rpc('walletpassphrase',[value['passphrase'],300],name)
            message='Explicitly opted-in synthetic key recovery '+secrets.token_hex(10)
            signature=target.rpc('signmessage',[value['message_address'],message],name)
            api.require(miner.rpc('verifymessage',[value['message_address'],signature,message]),'Recovered encrypted key cannot sign')
            spend=target.rpc('sendtoaddress',{'address':fixture['funding_address'],'amount':.25,'fee_rate':2},name);mine(spend,target)
            fee=-target.rpc('gettransaction',[spend],name)['fee'];expected=Decimal('.75')-fee
            api.require(api.balance(target,name)==expected,'Recovered spend ledger mismatch')
            backup=output/'migrated-encrypted-descriptor.private.wallet';target.rpc('backupwallet',[str(backup)],name)
            row.update(funding_txid=funding,confirmed_spend_txid=spend,spend_fee=str(fee),balance=str(expected),original_bdb_sha256=value['wallet_sha256'],descriptor_backup_sha256=api.sha(backup),labels=labels,scope='Wallet policy opt-in only; unchanged Testnet7 consensus')
            target.rpc('unloadwallet',[name,False])
        target.stop()
        restored=start('descriptor-restore-default',False)
        miner.rpc('addnode',[f'127.0.0.1:{restored.p2pport}','onetry']);restored.wait(lambda:restored.rpc('getbestblockhash')==miner.rpc('getbestblockhash'))
        with report.case('optin-descriptor-backup-restores-under-default-policy') as row:
            wallet='restored-default-policy';restored.rpc('restorewallet',[wallet,str(backup),False]);restored.rpc('walletpassphrase',[value['passphrase'],300],wallet);restored.rpc('rescanblockchain',[0],wallet)
            api.require(api.balance(restored,wallet)==expected,'Default-policy restored balance mismatch')
            info=restored.rpc('getaddressinfo',[value['message_address']],wallet)
            labels=[x.get('name') if isinstance(x,dict) else x for x in info['labels']]
            api.require(info['ismine'] and expected_label in labels,'Default-policy ownership or label mismatch')
            restored.rpc('walletpassphrase',[value['passphrase'],300],wallet)
            sig=restored.rpc('signmessage',[value['message_address'],message],wallet)
            api.require(miner.rpc('verifymessage',[value['message_address'],sig,message]),'Default-policy restored key cannot sign')
            drain=restored.rpc('sendall',{'recipients':[fixture['funding_address']],'fee_rate':2},wallet)
            api.require(drain['complete'],'Default-policy restored spend incomplete');mine(drain['txid'],restored)
            api.require(api.balance(restored,wallet)==0,'Synthetic funds not drained after recovery')
            row.update(default_policy=True,balance_before_spend=str(expected),confirmed_spend_txid=drain['txid'],final_balance='0',labels=labels)
            restored.rpc('unloadwallet',[wallet,False])
        return {'mined_blocks':mine_count,'mining_limit':3,'original_fixture_preserved':api.sha(source)==value['wallet_sha256'],'scope':'Explicit opted-in synthetic key/script recovery; no genuine historical Testnet7 BDB bookkeeping proof','nodes':[{'directory':str(n.directory),'walletcrosschain':n.qa_walletcrosschain,'launch_args':n.qa_launch_args} for n in nodes]}
    finally:
        for n in reversed(nodes):n.stop()
