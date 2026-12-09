import unittest
from pisignage_cleanup_preview import preview_asset_cleanup


def record(run,day):
    return {'runId':run,'status':'DeploymentAccepted','acceptedAtUtc':f'2026-12-{day:02d}T12:00:00Z',
            'previousPlaylist':{'name':'TV'},'previousGroup':{'_id':'g'},'newAssets':[{'filename':'fabric-tv-'+run+'.png'}]}


class Tests(unittest.TestCase):
    def test_keeps_two_batches_and_protects_shared_references(self):
        records=[record('old',1),record('previous',2),record('current',3)]
        p=preview_asset_cleanup(records,[{'name':'TV','assets':[{'filename':'fabric-tv-current.png'}]}],
            [{'_id':'g','assets':['fabric-tv-old.png']}],playlist_name='TV',group_id='g')
        self.assertEqual(p['eligibleNow'],[])
        self.assertEqual(p['eligibleAfterTargetManifestPrune'],['fabric-tv-old.png'])
        self.assertEqual(p['keptRunIds'],['current','previous'])
        self.assertFalse(p['deletionEnabled'])
    def test_another_playlist_reference_blocks_deletion(self):
        p=preview_asset_cleanup([record('old',1),record('previous',2),record('current',3)],
            [{'name':'Other','assets':[{'filename':'fabric-tv-old.png'}]}],[{'_id':'g'}],playlist_name='TV',group_id='g')
        self.assertEqual(p['eligibleNow'],[]);self.assertEqual(p['eligibleAfterTargetManifestPrune'],[])
    def test_incomplete_reference_inventory_fails_closed(self):
        with self.assertRaises(ValueError):preview_asset_cleanup([], [{'name':'Unknown'}],[{'_id':'g'}],playlist_name='TV',group_id='g')


if __name__=='__main__':unittest.main()
