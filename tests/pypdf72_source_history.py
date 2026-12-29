"""Finite inverse of the current pypdf 7.2.0 source and test successor."""

import hashlib
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BASE = "9b45d83bcb6249654b7dd9d0557db717f80daf52"
FILES = {
    '.github/workflows/verify.yml': ('6c00ea49a9f6affc4b8194ed4f59a645e4d439f7bbcd25d4f33deccbcd8b56d4', '11618545702ccdfd19bac357812a908c236d6a584607ec554ec8cea0d6eed682'),
    'pyproject.toml': ('d85ea297e79c27c975d8f4a0d77c57215d064ac8e02e609f1e13aa1e61c36748', 'c8a762116b0f0d4538f08c9a81acdff2e9b99805e238b3824afc39e20a2a8c58'),
    'tests/ci_manual_full_v2_preservation.py': ('8b8351dfbaf8ff7c087873071e25f7533f20cc977ef95b1bbc4e400adcc53958', 'ee36de3048c83fda04ffbe7c10552fb95d27a19d5728d6543e4f95686893bb41'),
    'tests/ci_standard_preservation.py': ('98eb4cbb41a06995e435286d57fc8dc24e3efaac247e014f343ca6dbe4b17747', '3569b30c25ca147054dd515ff5c83128c8cbf4421345f788e2357c419ad1f9fa'),
    'tests/nav_history_header_preservation.py': ('431a9841edcf515fc124d5d609c8bfe0abf1655f68908b211e46a88abdc484db', '3f42f2a04dc104868632ff6a39051c8769ddbb0d24e4d92cadacfea647750ef7'),
    'tests/pypdf_patch_preservation.py': ('32be791195da8500f1cccc5e5c107787d3896c5df577b8e44a5e3c38f4ab9f7d', 'cc4314ee3dcb76502609bef70f60c6e932135a636c3d006945082ed72e66f74c'),
    'tests/test_allocated_amc_workload.py': ('1186f37238f5b0b3a55315a046354288df8b7b07adc71186092eaf9388e7552a', '456ad7bf9855b0df8554523998110e7681e06d6e7882bf89e79e1c06ef326d7f'),
    'tests/test_ci_build_supply.py': ('5cc4c9731cb80d3fea597bf6bfd892ff129b1a727db9e76f722df4f7ae0afaeb', '2c975a54c7a18bb4c7984144224ade6a65fd0c3a2f2cdde08edb11d228f3f5bf'),
    'tests/test_dependency_security_20261024.py': ('25f1ee2f3b87e794dad9972687c2e190dc2ca476c1c496851a77202c95a30c63', '91dbe9f321c5e69121d9117038c132ca828f6bcb5d83edd8be911fbd713739fe'),
    'tests/test_dev_reader_compatibility_history.py': ('8dc31dfc5cf9b4dc2c1dcf4ea2bf7acc5f5121bc71e77f3493a64a3cb444d42c', '025d76bed5796f84809fb71fe6ab8d94559c5f7afcb4009281d631f9311183e6'),
    'tests/test_factsheet_reader.py': ('7c5297e8cb66173d266f87939da0a00d1e46a43f5352b6db588203b58dcb2d7e', '970fe6551bf5f66215b7bbe1f6f2572755ff8310fa94ae6b9ab6b6cb951c7be3'),
    'tests/test_factsheet_targeted.py': ('519c9fa2a212723eacfbdf6e636cb706b4cc6ca2984d67ee6fde9a281058aa03', 'dd6701ff15f06039e3f6fa3b4ecc49c314fa420576a5e89e1801a9e37ce9b2d7'),
    'tests/test_factsheet_targeted_runtime.py': ('6f59daf243cbf8cb8b27e1fe000c279ecb35f91033ba19c5d2529996ae718270', 'f5707a7f246f84651c82d8bb1a3fc3d3e92dfdfb3aa8cacd4caedebe4fa70ac3'),
    'tests/test_factsheet_vertex.py': ('a81c6d8349dfb904bf25269fb3127c8b31141753b531c178b51c3ccd07b09bb4', 'a25a041e907e72c12a527ca6b26f0cde680c6ead39b92b3c163d7909c2c9c03b'),
    'tests/test_factsheet_vertex_dev.py': ('b35a426fa8c474f2d55a919be053d4cb2e1c8b8875e2eee7370ede4566b8d0a8', 'fe34751541c28c5cece4a345a4828c0b1efb327cf3e1a8cc1e96b0d137b22e1c'),
    'tests/test_factsheet_vertex_diagnostics.py': ('c3d6ecc19511ea7efadb2cd381e20ab3fd4fedd90775eb4aee5b310089068da6', 'a84f78414b7aece453fb9597c45d14e474f20e1bf6389d7b128485523fc9fbbc'),
    'tests/test_family_query_ratification_history.py': ('1594ee5553845d4ff93017fd396818763ba083507a2e1ab4c4a7617d946251cf', 'd1b52384d418b515fec97ba2014bffa85ae7fbd6b49f672e4f705dd3cf2b4605'),
    'tests/test_filelock_security_20261205.py': ('fa814717a6859aa77742b6201e0acbbb5bbba64e0ff961c73365eb2441be029e', 'f82cd26630cb23deae3c9b56a12ea571f1d8d9d60c528d50c6e68a64be9292a7'),
    'tests/test_hdfc_review_pilot.py': ('8f61c495b25eba38fd7c5ad3c9e2f1eaceccddee49ab4c502d235b441511a695', '210e4d6daf76ef13c85bf2bb70a2843351c2ef2be5a0d6aca39ba13b859df041'),
    'tests/test_ingestion_workload.py': ('ab87651d7a115f0c5f6cf767a4504f6bff7fd80ca6398f5dd4df2800af5873d4', '09f36e1e5f8932be3202da0bd97c61b575e15464ff6b80ca91e86f1867059ff8'),
    'tests/test_kotak_current_workload.py': ('593bea1466c3ad422f6ac61a0e2631c86c4e04b3f4ca73e2487deaa361a05d10', 'd1a3905b6399b700d4be826af25fe3e17b3f342c820f6bf328ac26fb622d56eb'),
    'tests/test_local_factsheets.py': ('4745bc772ff598ba395790f4f099bd31a774ba5f57d1c43e543af81b1820b91e', '35241bdbc140b4ad8739bf3a176fd1512bde00f20bbfee4e5bad6e5204d0000f'),
    'tests/test_local_factsheets_kotak.py': ('f8a379ae15b3c2f13fdf801bfda0cd86feb1217888099aa2778694170e95a902', '55ab8b726e355d1c9f5a8aff8e0805f06fca1beab5b3d9422362627d1a3d26fc'),
    'tests/test_local_factsheets_sbi_benchmark.py': ('60e8eb47b8d0c776168516095ad8b6b5a0577324c8a6ee6f004957b07da48d8f', 'da6c249de565370bafb07eac3e2ba5eebdce3cec0d179e7b0349616f042b81c2'),
    'tests/test_manual_full_v2_preservation.py': ('65014f74a8a535d960d3854176455c060f0a0eadc9ccaeb8b3827444ca99f6b9', '63e4dc4618a3475c8b9c1e5c61055aec82a8a9ca1954da837799b3d57aa9db03'),
    'tests/test_nav_history_header_preservation.py': ('33eb5c3b8f8e2e8cdfdea62c0c5e1819ded3d016d4f704f3a128db7d485cc5a4', 'a812c7292a489ae7f6298ef5faefd8c82bd6deedff3a43b0a1c6477f72756ded'),
    'tests/test_pdf_security_compatibility.py': ('0d29f1170bfc45066daada78bec75257bf735978530f0c5aaf8c0166054d695c', 'cbc3554b6389d17b09eb1c77216ec31573616864ae2fbaff199ee2d75d1fac79'),
    'tests/test_pypdf_security_20261030.py': ('2fde7e425c0ebc6c599253e455db82cfbc49f1cfbdb3eb02d475c48fcf3aa72f', '401d07a590eadf1820b8e650285d0110d49eadc063b603f9a1a10b50445725de'),
    'tests/test_tag_deploy_traffic_history.py': ('f961118d911d7d58e262a760a485516f757884cf3a10168c3cc23f9ff9fad62b', '8c2d3d0d86dc8b6ef55d73db1c8856c60a87f7ad54201750d97f82d1806899fe'),
    'tests/test_uti_book_pdf.py': ('61795a91563472d7dfb716f5155f3029144f89d55d5c6bf2192270d31909dbb0', 'bdeb8d152abaa0764fb2e74123711588859eb752c91b5fda665365d3e8c06bff'),
    'uv.lock': ('7aa4f8f0a96bb467e4229e40207f92e482c8b93fd4fb7e3452e16fc21249eaa2', '8e301cf64125793fc4644aca548c824c4bab94f82262aba79752688f83697343'),
}


def previous(path, data):
    if type(data) is not bytes:
        raise TypeError("bytes required")
    try:
        name = Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return data
    if name == "src/mfdataindia/api/app.py" and hashlib.sha256(data).hexdigest() == "0578a0e87b2abb08d1ed6419a7fd8acb31a38617e561e5fe1f7478b0b37fffb9":
        old = subprocess.check_output(["git", "show", "dc3281a013ce8cc3939b48e76ce8c255ef269047:src/mfdataindia/api/app.py"], cwd=ROOT)
        if hashlib.sha256(old).hexdigest() != "81771e184fd1f8f9d1ddc32e701698726fdad6254aca73b0f785034595fbe652":
            raise AssertionError("family API predecessor differs")
        return old
    if name == "scripts/prepush_fs13.py" and hashlib.sha256(data).hexdigest() == "5320928b9104ba9d087501c635146a82fcd8a0f82c45de9c6d013cb8a7650772":
        old = subprocess.check_output(["git", "show", "c11f78347d10f1d85e0ba9cca84668b612c2750a:scripts/prepush_fs13.py"], cwd=ROOT)
        if hashlib.sha256(old).hexdigest() != "5aeca64ff433d7d8f50de5dd0e4cfc9783084a7e599803fcfa5bfbd0da637266":
            raise AssertionError("current admission predecessor differs")
        return old
    if name == "scripts/release_admission.py" and hashlib.sha256(data).hexdigest() == "70ad4e86bfadd74a17ccafb2785f40c279b9017ba2e168bd1774cd604ad4bac1":
        old = subprocess.check_output(["git", "show", "c11f78347d10f1d85e0ba9cca84668b612c2750a:scripts/release_admission.py"], cwd=ROOT)
        if hashlib.sha256(old).hexdigest() != "e49bd2437a1e84ed496e04ccb75e0bfa5951e1a8f7a5ebedd8c05d9fed3ebea5":
            raise AssertionError("current release admission predecessor differs")
        return old
    row = FILES.get(name)
    if row is None or hashlib.sha256(data).hexdigest() != row[0]:
        return data
    old = subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
    if hashlib.sha256(old).hexdigest() != row[1]:
        raise AssertionError("historical parent differs")
    return old
