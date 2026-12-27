"""Crash-safe construction of one offline team-server restore candidate."""

from __future__ import annotations

import hashlib
import io
import os
import re
import sqlite3
import stat
import tarfile
import uuid
from collections.abc import Collection, Mapping
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rcp.limits import (
    BACKUP_COPY_BUFFER_BYTES,
    BACKUP_RECEIPT_MAX_BYTES,
    MEMBER_REMOVAL_PREVIEW_MAX_ITEMS,
)
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.machine_upgrade import (
    LegacyBackupArchiveManifest,
    read_backup_archive_manifest,
    upgraded_backup_manifest,
)
from rcp.server_ops._local_primitives import (
    canonical_json_bytes,
)
from rcp.server_ops._local_primitives import (
    fsync_file_tree as _fsync_tree,
)
from rcp.server_ops._local_primitives import (
    normalized_absolute_non_root_path as _absolute,
)
from rcp.server_ops.backup_integrity import (
    canonical_backup_manifest_bytes,
    database_schema_sha256,
)
from rcp.server_ops.backup_models import BackupArchiveManifest, artifact_backup_entries
from rcp.server_ops.provider_cleanup import (
    delete_member_provider_credentials,
    fence_member_provider_logins,
)
from rcp.storage import AppStore
from rcp.storage.artifacts import write_artifact_file
from rcp.storage.models import SpaceMachineRecord

RESTORE_DIRECTORY_MODE = 0o700

# Every schema era accepted by the immutable server-upgrade harness, plus the
# current schema. A digest on merged main is frozen: a server may hold a backup
# that carries it. scripts/regenerate_registries.py appends a branch's digests.
SUPPORTED_RESTORE_DATABASE_SCHEMAS = frozenset(
    {
        "4404afe8b61ac3bc3ebac1c47344d7351142f3aa52dfac00c335318e44c80885",
        "cd7532568661b355e6d061586d0f3c5613e1ae517d676ed68c827bf38538c30d",
        "3e3aad963a94d1c15e31aee6e4e733d49cf0379d00daaa7f5d69bab8f310d3ae",
        "3442bbd2e7dad82e1e6d4537877db3b22f8c190b120768c485194e3c1d514d63",
        "b281008bc25c047ed1359613584340f5733bc5ac5107af073a6b6c6c99a3fb83",
        "265f95b4c67903a1fb660eef210e353fa396f449aea56bb2c07120661366cdfa",
        "d7b4345c366d052e1d9907bd85284f4072497aace3d605f334ed8d9489493049",
        "b297b2c3af598dc3f101fc5156f002a0dabe955dc6522a9a15b5706a770f9d64",
        "1b03dd24c9c7847456013365d3b41c860c88ea75e6d0955fd2249ae8745933fe",
        "1efa53e32fdded8386a5786a6ed30859afbc0c498138155ba5b4e07cb03864e4",
        "610b8c0c73b8a8d421f3a2e2c097abb93899e545dd91ee313c9954fd39be28b8",
        "95c219afa7153e66186179910ec3b304572fdaf0ffbf839adb2fb4d9472c560c",
        "cb78c167503abfbaef5cef14648e6d8e327796a1072ae1d1b3b3428148e68c71",
        "8e2c35d0d5c20a534302487341bfae9d98b582a7f6236dff49d7597d1b010267",
        "b898ddbf713c2a18ca141582f279ae75ff424488276ec7a531f48be941c7d209",
        "97633a6fc7c6cbedad0d176a440e372906218bf37e9ef4d24e4f4f9427c45fca",
        "92ee6855b0f145518dbf1c431960a086bdd7a29c74933c883852e415371ff60e",
        "aaab1a7fc9a6996d427401085cba9e634958545b43b5ea48e78b554f26ac8cf0",
        "cb3a72fbb67e484d25df6183f92d270e27e2ca3974cd84da427771449097753b",
        "c58cd53c1ac0f7d68e7824e2232137ceb8c50d809f9e98ca05b453421951e053",
        "e8886eb27ff23b0da5ed341face81c77bfa5829dad91959ed48b04efc96d5664",
        "03c57e98acad96f35a073003d43b3fa9cf849b11f9af36ca04ee6075e21e8c50",
        "5f05109ccda49892c4cd087d21ed2e3297db6e220762891dc2a8ec88838ccc69",
        "746912e9d6df9166427e67246c6a3847cd457bbe3cb11232b702b2b5bb81c9bd",
        "b414e4705baf1462fb56eaafa0e81d558e5db4e322f5b35682f3036ead84eb2f",
        "f7e46097e5a5b32e8e047a4256fcfedd308107d4aa509211a3a079876364bb67",
        "140fcef84b8b114ffc71c7226b99669af7d389fcf099f037e01e3df015a5d140",
        "2622ef8257a93c9bede899d866a8c127b68204aaf965042fb8dcff3a1c24b111",
        "faafa62520d8c13996211ac2357270e6c4a0899b7bf19ef7feae196b6a121e74",
        "f9ff146e02fc4f40e1c4a247946e8152bbac5c63f3944f0597cf546acbac327c",
        "137f33bcd6301e87e65bcb98107786921acb95eee8cbd5acd9f0f15e65ff0c84",
        "6c65baa6d250af292d0f15d4b1c29e975822cf0fda97dbb301b4fb8a706bba4c",
        "f5a3c2f597381e1c1eb0eae0120ffeaa0973f02bb8be369bb58b73c7b5baf394",
        "9c3e54e70d40b74e1449006a369e500a66879699d10ebbc019fd65453db78159",
        "feea42e61c89e33da57b19c7c9973f79247e361838c9305fa87c971b751701ad",
        "d833e7a9c2012fdee9494e6e5abcc2523e44145cf6bfe06a37e1a0e243afedfd",
        "c80c7cb971afa590b303129e06686c6ec0e081cfdd8c5307c111218a8b25e52e",
        # Agent tables (v68-73), pending fires (v74), thread queue (v75), coach steers (v76).
        "b8ed2421e756253fdc93a4c5081236805bf8b33b08aeb67fb1d947334c4dc1c2",
        "ddbc017f09a3e7ff4ce44bbd9e3c652dea2c2a39505bd136cbbc9ea90c5f9769",
        "ba42e91552059c5d6614be09f7434f9d386b56c6194e6a388eb50647432c9c1b",
        "02ea588a6ba12428b60bf6079960d1eccb34ac2dbd5fc12ac770bdca947cb218",
        "8db62e09e7f221113d3d296ca3af0eda6e82261fa5c00bdd006cbf7eb1a8405a",
        "5bae964f6c1d983e3fd12fdbb731130ff3c1463407b9fbbbc76d141901c5684b",
        "90c0d362877c050f985f43403cee3738368edfc68d002c3c1f4a8cbeee4293c0",
        "26b84f8266ebafd94fbe6dac85ea20ee34e9a4c559ba90d56600ceee8ad81dbe",
        "1468246ff7b92da2c3063591cadc0607c524246ec81399eae82ed44c58b4b67a",
        "5bc239ef3bbdf34eeb0ba8123bba10d88559eece98d5bd57cdb0cf2e92bdf0f8",
        "64058d031291aa5f20cca4c2e1b823393a90580f976cb161a7f1761bcf6fbc23",
        "804f3c4a2837f21aed2eb009aeedff26bac731a12fe80d17d53f0d2fb0154999",
        "bb6bd418311c5b0a5caebd2eed8c9b0d738d2941e9604cacdbe992143a96df9f",
        "05095de94823752b75afb91025690d49f9608862332eaf96719980b941013b8c",
        "0603bc7a67307330641feb2885987bc6db72edf3aefd71dd0f88d806ac021dcc",
        "52fba32f73682c7c325cff1a359e6e8034dd56f34595c1749891bf33a22e8a50",
        "16f963add9f5b4ef3e119d0bd2c828818f0193b79fcf7dd6d43c1a14323b4fb6",
        "2526db93946b92b0e91aab7770d991acdede0c45404ed9f458ff5ff33df329f7",
        "7de4fae88661521f71c6a946bf2bbb649cea056668effd6bf9409d624c79bf9b",
        "97a3996d8d4276c99190244ad8a7bde1e2946cffb94970af0d1d998534c43fd5",
        "9bbd75819c64c8c4e132780e1e3b06d0388e91fa50b4c85b798d761ed1edee72",
        "9cae66d31475158941a19af0e5e693b21e357282c4eb007d4930a6708824f87e",
        "a15136d9229256f07c9a547e175eb8f9d7dc0b93532594f848048480aedb940c",
        "db985de0b7d03d98f85282a86e469ff9f4090c2972112cd636d0e9a8068fc8be",
        "0607692915b886bbd58087a5672e41bb16b9e07045a7f470c74d24929d3e77bc",
        "20af302fe283067769b4b5d78635d7e5359b48069a1a0fcdc3a8e8c21079c4f9",
        "70bb568a7d715601f239f2116a25d0ea24b131887c7c96386ceb32a013d8fe97",
        "2132dc8d7a5a2fc215b09816624d212abfd44ed5eb5619c0196cf065d1569500",
        "2432ee384fa9ab3eeb8e657f0e8f26696e24f67bc1e06f6f52ced37e9e2b3cd8",
        "4b2b96b62bc6e7a69f9311b76c036da1962daf2041c0f423e4cd8e1863434fb7",
        "6928cbce61e4b01b96b531e4e3555c874cc0a166b9aec83b030b3d023eec1d3e",
        "6d92672a970e67b98c0d5dd02c55460dd8451e7b6b41829a196b03d14673a12c",
        "8a6581d184fe2cc408eb30c29c0f2d3807cd249d0444b0b8f1b12e1dc07718dc",
        "949fb1030cf90d56078d01346116e699a01ed6e1a8cd305293bbeb669d46b1b9",
        "f5504b7839a67d1a3e156f72bb4ebb3cf232763a1bd56ca17d2b5618227b6581",
        "06648185128e17b509fb431adbb5cb6b4b2b5e452a9710c3f1b91a863bc026c9",
        "2486a78010708a6af3d6f1d948cd9718bc5ab25a25bd997c6850f0f87005a03c",
        "2a619610a827a8d9f255f8260c809c414a32144557914f4b30a7976046b9c679",
        "3a86e40854c119e43e2e3347efc4d72971e41875d8597be931f4e6c506c45aa6",
        "68d9192e3ea22228ab17f0ca600eef1b0abefc7a95a4434a495e061108b6881f",
        "750caf31dd74d479ae7e9a759be11ef887e5397e2a1112e5731c54ff73b118c8",
        "90677f88615f125591332dfea5bece61b59464ea95469bf426125795dbcf3024",
        "96210162c036cbc0532a2ffc2b7d0b7f585e7f9a9ed21208759e4e640239d7e6",
        "c2209f196a690ca7d98f42c218a8d55059e5c788f8840e1e4719e3187ac1a3db",
        "cfd3d20a50aad3409653dfe02eb4783f69f7f8931646bd3b7a25eeaa67764741",
        "d1cb0432efe53b241bdb1fdca8c6e513b9ff79fcc72146230ff975bd9a37b8b5",
        "fbf8c94174d36648b588100ba11dc1f5dd521b9fe69e30d339a39546566a4aa0",
        "2b17efd8b903d8f0d05e6047b3ef55e727d31e5f03d1d0bcd6ec1998e2bbdc00",
        "662a2eba962ce2221e5bbf08e078ae49a2e8ad0f1dbb1700967c0556b58fd460",
        "036d7cc43f55586a4a4f4da2da65bedd2ae2d5e8d081608857f0d12c5326316e",
        "6c3d225f51706b11d1b00ec5230dfeab0401768706a0a1d96646a7330b2501de",
        "8645bcda2e87b0f974630935ab73fd89bfd32e511c564222010ef9975297b33c",
        "ab41bd9be6ec2c5232ef8fc991523282d558068f3bf694481d33705cf1f7196a",
        "bd1d9e9c35addb0ec9e1a8508b87950be13e78a7a2d5b38fb20a083326887982",
        "ce0c668f05adfa0aec918a23cf8a4fd8fa3f7701d9f394aa5531a276e8165bf7",
        "d9b888aca27f108590601c8d31ccb9041c5dd9dbe08c1c0df452560b216722fc",
        "ddc1e5823979a401606f93af4387c142e46e1df149cd33ffed3ff14fe1af37c9",
        "e240214ede3551693eb8ac4a6e816b093dc342967bd31cd8a188d0a105506458",
        "e6fba0ea9a5eae89f7f2fb27545be217a593a5d85cd7257f8ec65c56e8a05ff6",
        "fbff59b07199e041137af5ed34ac7a8283c1064c89a191a5a922c4e0f55e937a",
        # Evidence flag origins and episode merge requests (v66-67): fresh,
        # immutable fixture upgrades, and the in-place compatibility boundaries.
        "1e2fca8a33014b546fa5ebf0142fee3eea350b3bebd721525b4ebd071ec6bdd2",
        "262760c79fd22e2a56de71f1eaed73965835247dd468a5144105126c098314c9",
        "317347ecb1e6aeaf19c516c81bbe83a557787c91cbaeb3936e71c5ecc3ae6311",
        "389a2153d491b28510a97721f781a339a8faa8e13e642ca830986c6db41071d4",
        "3d336b217cd0a0ff0eb6816f44952587b92db7e5a9cfa83f887e375e1aabbefe",
        "770421344730051d3c83a33a5529d3d6605a3ba4f9f126adba341ab6c135c164",
        "9cf811f5ea9df5bc27a087dd2513eebb6df40b826d2473ef2de2c997051dfb6c",
        "a213976f92f1ea0db6d357eeb2e6c66752655eba884317971ffbafee1ae8689f",
        "b5312777f7e3b549ba731bd84ebbab3e10506aaba13b7240a52ed9640b83b098",
        "bbdc1e93b9a7a314ec6219b291a16dd319745c09fcc51f07d4f8334bd1c85600",
        "c50e784c64ab3dd7aef001e4b2ba36b6c685dfd01d809e3919e6801858df073e",
        # Per-member provider logins (v65): fresh, immutable fixtures, and in-place upgrades.
        "08d00f98fae40efb1c2b645802d46bb38f90ff5262552fb3029bd5c005889913",
        "35aa4a2ca0425c7d787a40dc8988b1740fab2a8c1d676ecc38b71cff026a2cfd",
        "402916087cede254a0718cd0ed8ce47444238fa3b62752cdfc6286927e03280f",
        "4428e911a42b063fad2f3d5fe8f1d28cd8f96c2d41584a49c997a1dfab61ea57",
        "6104d46919173c5796f4402954359ca83b9ed9a63fdcdf4189205c77d748b6c4",
        "6fc41d1de162a40ba97127937c2c7a4ed58c373f7b09d4e1829c6edcaae15833",
        "a7b2a68a69bd609761e19d5c1b740ea7741f3bb705580553f35cd7c8c525144c",
        "a96a0b57f05f228390f1de1d0fb9fba6e24bd15212eebfb2410a30ed5c2b1cc4",
        "b4bf07bdbdf37682f9f18a0ae4423dbbd6a408256820b17673810c2b9d282128",
        "c0a56eb2e93a1e454164aede5ad0135946bcca05f366a2bf66aaf3b6f971c852",
        "fc9a5bbdce66e833cb6de4f82f8bbc9130f8403680457c6c50eea80b0a59f3f6",
        # Per-target consolidation (v64): fresh, immutable fixtures, and in-place upgrades.
        "8e5862b1bfafe8a9e5556405639b6ec8a615a15532d7eee9d6a0c68f1e1806d1",
        "562caa199e8c92719449de5201884e41d3a4d41686b3faddd8c412af5e757adc",
        "039daa7c2662baf199aad9c328d0614d35834ba27d9acf0964f530d51115b5eb",
        "4f46b1ff761fa0ffc44fe34f99cc05f3bb4bf61f964f442ec1ca86a9013dcd3d",
        "74e2db6a52ad5fe9ae9745227e164e89e38a16e8b468c55fa852e6fcd543c87b",
        "7adcc5e1db7fa95cd6445a48969daa1efcbb1c64f4d45314bd34d4618233c3c5",
        "91fa1818b7b9e71c8a2c0e567a6c75171812adc6c50e15958e5e72e4914e055f",
        "a0e55acccfd652f26d3567d801c443413c59460cd0ce17a49efb71ce4fa44823",
        "b62114df3c08258196296e2fbbb4692a73662df289ee2bdf52e8e175b7f5bf75",
        "c8350af6255a7033d7c09bd756c4d83e5656a54c97289240d19821250456f925",
        "ea4b00da1aaacd2c8c5a0b45656c7da99abbbb60534911957b6e0972de8231d8",
        # Live Paper (v63): fresh, immutable fixture upgrades, and in-place upgrades.
        "14615397c3f599d096a656ee22f3c2e91bcbb6e079c8db15773f39a1f847705b",
        "190acaf47763878ceea7f9f187c91f49cf83b36d7678dfb069038171ad2333bb",
        "1f416682dbd31b8046cee749b7f2d7e899510b4560a59f9050bb4abce428e6a6",
        "23bcf164f89294fd8679ff78651c4ab8f36fa1cd94f4185d0e087038366bf18d",
        "46bd4faa3ef739b45f279abc86940de8c37d610b2abc1c81294b98fb43ccdfa7",
        "721aac969b2bc6c75e638c1535ba75ccd152b6a4d8edac0ece8ce6b8cacd7418",
        "73431ac7d37c91b7366e6fdbef388d051bf93cc28b40be518aafe33cb9025d07",
        "a9d0562e10adc42dd1c2e7a3e602c9c56e735e8f7d951ed75eb026bbff8f6a18",
        "ab5e605dc45f9ebcfd591055a3a7aa4a7ccb33473c1f301ce484df20b13b5eda",
        "bdfa5207dd9069020a80a154d003daf4967353d5c7c9c1c1c348a29f2cdcec46",
        "f0d5e88d5ddda33cdd4f2a3db64d0513877cf5cbb5167a63c9ad16a6ad609eb3",
        # Episode lifecycle refreshes question cards (v62): fresh, immutable
        # fixture upgrades, and in-place upgrades.
        "110fbdd0ae9273d7dac6ac40870fa9780447146b979b10ce6650144df904e860",
        "16057c92b6029c6d31571f0a5636bb83fe0fe859daf402603ba6d66d8be00edd",
        "217439403d4fbdad3df5bccb10252a20b1d8bee43effefd0816998cfca66e89d",
        "67d17603440960ceae8e020d4a3235e4e5744372a175e44f3a5f40199a841bae",
        "6bfddf6cf605bd70b22d21c3d52f3b36487ed7d5b54bb3971c6182aefdf5a28f",
        "6d35e5a70db5c9d83955c4bee8d9c9bf24f72332036844c1a5919bd5d6175447",
        "848edcd6ef8ef85dedfdab6b0513c67a55911f69104eb54ff93a63de2bd4f316",
        "88b027c911dd945945355054ea41c5a441d0d6eff9bda4038ba109b4202e1406",
        "90e8be6d8f898b54ba382656a9b81421814d0a1e0dd7581aa7ec12f0a8511897",
        "a1c1fd7e492232eb7fffcbf3e4bd020879d54b306b0717ca44ac41fc00e93afa",
        "b5c8e0b0ad193509ccde8fc0012535febaa38640fae7e5bf0c53ce88975cf75c",
        # v62-end
        # Machine settings on the space card (v61): fresh, immutable fixture
        # upgrades, and in-place upgrades.
        "1f9d439edf04b3e88e49a52d7dc51749ed240d3008b8722740a9bf77d291a3fb",
        "210d64d4f2b17b27f024060980c7b174932a97a179a1ab2ed041bc241649e398",
        "34e853acdaf5460866a20e0290e0e4647da709509875e4bde6465a3fa4a27f65",
        "36a764bba44b519c66935e81cdf8e706678b59f5621f83d563ca077bf444ffd9",
        "649a28a292afce69563551eaa8ee6899c0b7e978fca7d8896bdcf2485305db3c",
        "94225e451fb090f3c3bf4fec97e11fef4c84710d644a2efd7de035fcde191bf5",
        "97698471ca5a8a26b409a410364435542a4b76e3ecda70f5c8c68a7212efc2c9",
        "a0e0048968d9038cd502a9c9f489d89a29edb99e01f5a92dc4bb05a8f02fd066",
        "a25f0d17f38a8a8006026e616d6bc8d505696ebbed05bd737f103e066cee8986",
        "afbc146db1ebf1518f44c8f91b7431108e6d07aa90722ee53bc3f897c9b7311a",
        "bd45956be2eb00efed74713fbced0bd94948aa0f03876d517ce396b01a0556c4",
        "e20d949d928ee32b0bb5dfef1881cad18b9c8e4a3f53f26580046c980c64dd2b",
        "f353ac420107c10ddbd28b74acf19fc2d66f7e3ca06b4d2dd5a2a149cf253012",
        # Chat forks (v60) after conversation names: fresh, immutable fixture
        # upgrades, and in-place upgrades.
        "292cf729baeb529eb6c37920df537da471712be9fe36e08b3a9e0ffe5c27d130",
        "29f373777116e061534fcfa3a4262725806e61ad45d26fc43ebd47efce6ed88d",
        "2e9ba1a17b6552e35a15d1058d8a0c7bdd5dd6f69e4e12a8030206d313136ec1",
        "2edd3fce460765a591e8eca7264eff82c31d42c0de4fde2c3d483923e10f0f82",
        "39808b37449d3aa00d8917c9a1e5629f78638718a94f471cd4de517c160075e7",
        "6a1f4ede3f9974cc0d3eb25ceeed3727f43767b276d4a5c45712c951918d1063",
        "91cdccaf937f96635e581ebb6671890a8eeaed0a5a43b18c0f134a818b95f922",
        "aab27836c1b8cd138d4c55801db9bf332be953c953f409af9832d9d879ffe310",
        "be7bb3cd6a940288ba6dc7107a72bd0d6038057efaab8e6f81a95e798f778a2e",
        "c4417dfdba0e0e482756301ae7078fd3d6c135bca90e99fbbffe1457113f93dc",
        "d3bfb92a5e44f8b0caad37a7116b41bcdc2afc2fbd7cb8c7f8df44428ccf61da",
        # Artifact storage re-migrated after v60 runs without its Bulletin trigger.
        "368d427899ee21e25e5b86d31d279c36e77354ae8010231b71b5612bf6630705",
        "76a29f571e9e3982e84b3a758c6d5f38ebc154f0fdbae77e175b8eedb0a06358",
        # Conversation names (v59) after project worker seats: fresh, immutable
        # fixture upgrades, and in-place upgrades.
        "2b2019b71037bd625ad8f0efd44bb436e9a9fc9eef87fe6543bbe773553b37ad",
        "38bb839392578a3eaeb1f451e1288bec661b15d939a69cb89d7cb1125e587a07",
        "420cd3b00d4037a86d12438b9c0d757a8e09039cc1915cecb83dc2f10b252afd",
        "6038865d5bfec31d40a77be5cd7a039f8e39ccb29eca76cfc522150bb728b077",
        "7d5de0c60b64aa4d1e43b12238669ac76bbc9bccbf4274fb53f5516088ad9cda",
        "a227ed02ef4c9df0c7d5ae6cefe70a25ea7067387278ea9fb57bba0c3d8dc673",
        "a4bf3d1fd3ee0dab47d83b04da6182638fa21f10317d8fd09b9d42e501985406",
        "d1c9e1ea0a0196be38389f17f87e146d77a819064d01c11cba83485cc7c42e7f",
        "d6a222335fc3f1f84d8f8e727c1aed2c507f6ed693b31c82b0ebb64174f109f1",
        "ed134ed71614c41da2f0cf2f6841476774c8c78e5731a851181cd48b9120614b",
        "ffcaf3b6a5077ec277c87a7283b644948b742febe0c7ffc03f97e171495e8568",
        # Graph branches (v56), Bulletin channels (v57), and project worker seats
        # (v58) after project groups: fresh, immutable fixture upgrades, and in-place
        # upgrades.
        "0349cd178a6673c8ad8b8e14eb282b58f1eba5a353f62914e49a4a8ff237a1e2",
        "1dbb1fded84d064ef1d5af68c833701f619ae364ef8aaca367f8c36d8ae12dcb",
        "2a0424f28f11e78e211562714bb1a52e76b94cb2af0623dba90508fec872c8e5",
        "3346b8974c91119f133b21d263c32ed349305ec822d08f3a8d69754313e7c82f",
        "381262e8aa1fedea8cbb4ed66a649a3c407c7d85fb6d9b19f33c776ba3b937a3",
        "41f6d11bf33e252bb79e6b7ea8941f5d0ec8162b1ba2b1c2d194e069c6ce74e9",
        "49c149981b132d103730f8c0ada875c009d8e5356de0dfc969da962d78e4a3fd",
        "860ca895942d74b5597f0589418c5130719d8e62814ce0f3d9d88ee1cde877a7",
        "9aeede4782272b2b0153f372439ca68b979202aae5e69ce96e40a528f12a5cfc",
        "a19337b38c0d3f3ca38d34734bcdc85d49ed7af38befaad19f0566ce70b9102d",
        "a57a3301208d9894f43eeb33139d671501878789035ce5883801057a35b97c41",
        "c018be254903440cadc0070417b15621bd6619d8f23ca9657af12d7dc937bc44",
        "c55c51153edb4810651a785e5b1dea83fd328a3c3a5c015378853e504725271d",
        # Project groups (v55), fresh, immutable fixture upgrades, and
        # in-place upgrades.
        "140c45bb100d25a6d15680221832c87cc0160748fbcb1d45a72b516de9be8dd7",
        "3552237364430df622671288eee42a1f2acaaf37542b058c7e7d8bb09ec7387e",
        "3c10f527714880a571a8920cf49eac05da034a215d838a7fc83b4cd6a6173cf2",
        "52c70c4b2f2ef9c9f36b026bba6d3c50a0387d295e2b1e60118021e60477017f",
        "6bff26f0875df88302ceb9cf53e7c4d5d8e8b10642e750aad2b14193b396014e",
        "7cc09f0da05878642a2fb7d50494f7eab64254eb3f211af239cfab0eb75172f0",
        "82aba6f3a0c7f85df958f187c1e2426c3d4f52aa40f4fb60b92e0ae46facc8f2",
        "a74e8225bb86d4ad840689e4cc54c6be2dd688eb43438ee4f845fe54ce507354",
        "ecaa7a5fa0e717bce9291e492ff3709f87eb5baaec3ef2cf003f1a77540c5ac7",
        # Agent live status (v54), fresh, immutable fixture upgrades, and
        # in-place upgrades.
        "0b8af07db48acdbc51e7bc49dc545c54f146e3b0498473fd33e617cf175854b9",
        "17460cd7ec7914f53357dfc1603f5264cd35abcbaff51cd98ad2742963732f11",
        "2ec06d805c52a9e63321a8354071156131ae72aae63d7be81a663fe9f4746c04",
        "3de278b870f38f16344431025d4bb9d9d44b73a71aff2e5276a5d1d68e1899e3",
        "5511fbdbfa94101781221004532e4f8454f4873ec81267918b80b22952fe9c7e",
        "5e60570319d02f69ca1073125a99dc3c00b0d0dd2f5582fe7aa30f1aab80f6b8",
        "6c3246d19fec9dbb6974641e108ea3bc8e0d494f24ba3f05da510120f04d4890",
        "826eba43558c5e57a51fc419ccc4583fa19f36ced9794b5ecf1dea2abb31c6b6",
        "ef0fb179becc223728714f075d3378614f8a905371cf17a9d542f70aaf85a9aa",
        # Episode report deletion (v53), fresh, immutable fixture upgrades, and
        # in-place upgrades.
        "00cee1bb5eba80ca1ae6dd95a8b977d7ce4a0f612ede13bcf0e1091ea11b47e3",
        "139563cc7df5b82e1cca82c707d8a28fc15f2242bd58a6d7458ef869d96a058d",
        "2e5e8d58436d4d891abdb7798a8c07cb7b6bab2bfacf7887c1f2d273d3233a58",
        "44f4a91bac4ca0e65c6f4ca959cb6b201170c9180d85994acbfce900ff422299",
        "5d0e1b8591615859f5b1dd71cc43855aeba4a2346c7e9a72f1ba18738b0929c7",
        "8714bdf47764e07e4994bfca920bed1230bb467c9993d971ace4288efd2631b5",
        "a0052d97fc2b5dbae075cdd5caedcf8a5e4f229d4a25029cb1b37f2ebfa7f85c",
        "ebea56d17097be1d40f319d333e4e42d7e702cce1769a718d7f964ad53dc9d94",
        "000514cd67ef7e2ac9aa4fb61ab5bb486d09f37ac66eb8fb3882906e2867f500",
        # Per-branch Auto-research (v52), fresh, immutable fixture upgrades, and
        # in-place upgrades.
        "58e6f3c20eba29966620b89c4c007bed285e884e239ef22e7d5543fd5bd96c76",
        "1d04767078cb653f2c18867cfdcdf539acaa07a7ea2607b0363cc8c72b746395",
        "9fa201b3a56b5141a76e718c223055a5457234bfe3490b391c3891f6fdc11319",
        "f05e22188fc86004ba707effe39101e0514b1e09a6733f43dc83776d00a3cb0a",
        "4bf6e619daf075ffa34ee3fa51e8e112f333d2f665fab72e4e980674cdb807ab",
        "844b09827ac2ee52816a212ac15cc458fc7f171be4d41e83f728243df086d7ff",
        "0e927d179c35519c5fff6f4aaa5eed62590e5af05865f519c958cd571d95e7e4",
        "34222b2fd761406e5fa737101f98a5401946e068609106c16da3fe3974612072",
        "d3a0a5b3b1ac64624c68c90400dcaeb2df8c9c4f842ad50ca54925021a94890c",
        "de2d057fc612bab8d5ab26882f23a0722972c04f360dbf2393055175846d9de8",
        "a6367104bf28a9198e6a6c2dbadf42e9e20f04be91486032f87bcc90125b7c0f",
        # Evidence flags (v51), fresh, immutable fixture upgrades, and in-place
        # upgrades.
        "2e46ed4bba3131503a693b110e34fff7ef9d07f46e1c393014fbdc940ba43f82",
        "30692906d9f9ff0fcd2378df68fa4ede75d1972c048b4dd6af277ec98c9fea98",
        "38e32a697f14d56bb379855ece4549ba1e77e77ef3dc1d7c60a4bf99525c02f7",
        "8343f064e16276352f5d6fff0730a3719e642796449fe40f8a8f5c7caf2055cb",
        "9535f36977149015f6f4f217e81705d23ed42ea58e54148400f5a72cf8afb77a",
        "b0d534c67a5bb645bea27666e0f9e87cb2520f2e3088b0ddb1c3bc843316b438",
        "b651a6f034480f6fd565bf2560a0b5b540ff69d84f718e572f85766a405cbd9e",
        "d0dd3694809f6867c4d26a18960b30eb0b276470d1dca50ea175b6b55a571510",
        "d6ea8bd3ec0b0ab89b66e68916954fb6559e745f0c6565cf7dc6fd44ffc3c562",
        "d73950ee7d5940660359108438651b1397e4845f5f8e37c0f84552736ab30889",
        "ff6937ffcd4f294531941db0e3fb98a923170edcc631a3383ee943339e7b1882",
        # Personal research view pins (v50), fresh and immutable fixture upgrades.
        "1b40b67a9194af261a13b165130a6885cd61177cac5894ba642b0e56f08f0dfe",
        "4283a05535b3723919dd83760835a4c1f1856a1afddf95b8128c41b9cc454eaa",
        "7414bcd5379228faf3fd8abb7e1f2ef17a8e3b4a8c2207f73359301bf807636f",
        "7df4e2c8b6888d1556d3e11f6d722c43eb71a61729557032dd313199c7674e19",
        "85b334e5b2a647a2e9a95c5584960e651a005c8a4dee7a15c839421f574bc01a",
        "c489b9986134690203d17ae5c6c6bb20e6b095f013d0ac7f08827c1424af7add",
        "c4bb62c104b30ab84d7877b4afdab4a553a48eb885c7e1535160a5070e61ca27",
        "d613ddd85137c3a9c1963831e4bd5c23ca1362568cefcb5058d7a79dcf9eafd7",
        "d75783004c21dacb1c8409bde691b8c60113e3db7a0504d5161cb94c9153a3a2",
        # Transactional resource watermarks (v49), fresh, immutable fixture
        # upgrades, and in-place upgrades.
        "2ac59846e73c9850643d4930f28cab997b43703c02972d43c7bb4328466f0dc4",
        "2b88c00a85bdcf32d8b6ab0352f2b3feaa70ca0bc8347421d6dc18d7d9a2c063",
        "394d0e82a28d1a8a78a926f933e6597d478d69796ab07c53b4c36c366d632e80",
        "7e4a76fed510f46929f54862775e875298d4d844dbf0e6a11bedb8c0ee9dc2a7",
        "7f66b3efac8fa32288556e68fbe15752be63193efa02988368989e94ea0f1d7d",
        "8f160d42d7766660474e7405652711f71b6ffee9866a29e378acf93450a6d0e8",
        "b3a29dae5e1b41b2ccbbfa39f348653051a8e782c7421f7775e693bd2fb815f1",
        "b8f5513ea37c88523aa5e5760b5b4c8ae8a9bc869a4c17ab28119da8477ce19b",
        "e136144e7ca5daaa785170591ad1075b63a36be5ac7170327010f18995f4a848",
        # Graph seen heads (v48), fresh plus the immutable fixture upgrades
        # and in-place upgrades.
        "005c7faf995666de703a7d5fa51e41ad8aaa0514c345f8c6289aeb93a52ddb25",
        "1efb0f24ddae48d026f6c1c1399cfbddf31bf3dc08a119a7ef2870dea6c940de",
        "1f73be94ff8bbc7e6b7c19df4a14b8c9c6bb19281a672eefdf20c31f36ad6094",
        "47259f331d9a576b06ae672b40d430125d3dee79e81d49f35d2c2163c2e8e838",
        "489c353c87910f39ea932795dafa01858fb49a204228804c25e3e0c471a94326",
        "89d3a4f88f9bccca43dce02ff6f969d948f2667226fc83eac93fc521fcaf70e0",
        "a7c2c6815b141585f4c43947c469ce2252a3a5021db70210dcf5c1d5e337bc0c",
        "d46122657ecfe5910d2f7f9b06fd7f7476db837fff851d6cda84c87f332a02e4",
        "5bbf9a7ce6b4b22463e8196e2a964eae2f223874a7241c5a16ae28430285c01d",
        "9442c15a01b9a012cfe53b1f7c844f928ab171bcbc789d003e727d8af052afb7",
        "ceab96cc97971f3fc8a70872fa7dde9c7e466fb70bf3ec1c032835aaafbf6f0d",
        # Branch names (v47), fresh plus the immutable fixture upgrades
        # and in-place upgrades.
        "d725078e7dd9329f9dd3e3a6fb80c44fa0222875d5070ffb61fa880211e6397e",
        "24e3fa84a0f6bf23f38de11c583bbab6a2cd8b65c72a3427f7d9750de85ec00e",
        "169ec5558da54e8991d29306dfe829a06fce135b9c11f8addaa6c45d0a54ad24",
        "ac5d4ee325d3881826d08449d9757914c10ddb68c54f6ec5dcb5e42dd633d56f",
        "f297a8f6d0014abf7e4f57373d85c28770eaa2095044fa4fb23ea2d033836e3b",
        "b8923e93e6247c07e83e52ad8f3ec4432a3154875e4faf00316a1d418baf7237",
        "2f8b908b9c466193f6b85d378ed0821ac7b08b97c677d8348db88d45eb4b5c0c",
        "3b4a2f0903d9e66b54dcc44bb62d8f4994fd2b2b70aa2fca32b8f2d41f35c4e5",
        "5be9e8cf63e3336b01dbb121c1e95e1ba817bf8f5562ec64bbbdf36a8362f5a1",
        "aece3e5e612263de6f0f0feb0f705d3d1c51c0fde26e7a1b35e5e7c5b97972b3",
        "fe4daddee853f15568b9f04e2231d0e8285c68a6203a014d9868e07a51988ffe",
        # Optional repository sources and existing-project provisioning (v46),
        # fresh plus the immutable fixture upgrades and in-place graph-run shape.
        "3ea6a2df34cb94d46fe0d641e695e165d0a18c925f94963411f19d9835a5cf85",
        "0c93c3c6c3b5972830f86de586dc9490b44c3de206e5d4ad21beb05327ea1961",
        "ae73688486278e856ac8a9cbd7c92a200a23eff23740a108141618e89e23d7b9",
        "e5609f0192afe5a5394523f4cfc8c01760eafa9e2f9c36cdead16b4f7a90ee43",
        "605d3118fadb7abbefc6921357d3c7403ff9e5a6bff0722ca091bc2f0d6bb6ea",
        "59fa391df515ceefa52c5ee560e4f2db7c11b385e5562013bb3376c47dbdea31",
        "64479cd97268577be05dcd19ab8a61277cc4f0a6fbeab6cf32587ea795984f9e",
        "3dc06a75f620242bd2f72e190d37f9617d37021384103f51a0b1a1a3115be095",
        "b859fb2e270948d8d52b2c26b2f2372c3b74492f0bf7feaf2e786a4fb7b73662",
        # Voice client request ids, fresh and historical in-place upgrades.
        "8239c39dfa87e7d8bc3acb91e54a06ccc2f645c9e6df4eaff6617038dc2872be",
        "40fb26ddf973e8c5c105b0301cc60700f1df3a7714598abc7513770047aeaf0a",
        "7b9bdce92eafa43ecb436e9f0469d07433b26988d0d63d0898586e91fa34e90a",
        "cfb3840a3fd6d4d97b3778dde2d58684695dd65326f1c584e064fefc814ce50d",
        "4664f65651533c211e536b68a1064d588af4f73274506b96b901d727d58a5ab7",
        "1fe0c51105fbbd298321d93491ecff63d91ce7485f40d88b11e7029bf12429cc",
        "29fbeab790be5e4b623f98c7490280e44dda6097f3120cf7eb39fa0ac884f23a",
        "3fb9fb8d140127663b983d598f28f2c4871ee0437b914603bed22a42f5895610",
        "4f00c596137fd088a204f9f28ea8f9905ba4e544e0b37b513d600e2b3d907e33",
        "6f842b75c902f12d82c0cf4523a54f56183953798df437ddaf10347c46cd0fda",
        "a2c0701b2c7dfacae97bab21841ba330f3142d8417746361eea0aab6702608dd",
        # Per-target Experiment loops, fresh and historical in-place upgrades.
        "c6db35af708b61c951ac40cba438e4c2d3888ce681e0ac16cbe65df9250bf0d3",
        "e46b4d477534c3701798b01b45d3529626236fab325cc600c9216a2168156f49",
        "6fd2e76b5f90a9720d3ccdd3fc27753516e1165237bb631d82531d3a8803093c",
        "5bfc0ff9db6ee91fe4fd3915de0838066910c1ad4c00c3a3004e1a3d915bebf1",
        "c8b4b5273b5d04c6862ec293b6d57046f83d0dd08f5b1b04d4ae67bffabe5736",
        "7085cb3e2e6dec86b6f4effa8f4e1d99640d6648a679d3f5fae6af2167243aa2",
        "0b0c5ce83844f12868de405171d4ffc7e6839c87cbd0829fbc9541ebb5190748",
        "9f8d6299091eb189a6c3395daf6ed69eb9604a3ec6ecca582908968716b1ed88",
        "529687b1794bb55dbe58d44160f1b95234aec29957cc0f43f1115bae26628da4",
        # Per-machine provider shell timeout, fresh and historical in-place upgrades.
        "103947657c32d80b70e02605eb95dacaf6cc967915bf9601bdb90a1cefefac6c",
        "84147ee5ae320f2e40579fb1c94a383001d821300d17a3e52e0f1a2fe437364c",
        "1e606e0ddffab108acda70383c9e5b973b45e5f0728014ae97ddf5f9ebb54ffc",
        "ed1c957137dde8f9fb9b75f8f6b3d47618817fe11f17a596283898825ec41f92",
        "34dbdaeafdfc40a5c8c570d619658841e4854e720d38272b2fb92eb898ee8fbf",
        "d5c70abef062848663243b2aa7355524af723ffc823d958c86e78bbcbc227091",
        "0e14969ecc0a1d8b27c1a0edfdf5ff93371cc94e35be13cd532c5c6ef0d0c0da",
        "143daa3ff673b756334f537fefe1f13b1c419ee8863f5276af755f2309d420a9",
        "e04ae8c4c6e357ce7425791ae8e8c34e3fd73838fc3a972a37f537a2d4b55f07",
        # Per-machine provider auto-compact, fresh and upgraded in place.
        "3e2a828c726a6d7e43ff7a411f51ef120f0da60907ad449a68a621e2505f33c9",
        "9194bbf346b5f6d3b817491af2189bbd3f3a38bff88c0c32fc22da7e069dc307",
        # The pre-provider-autocompact boundary as an upgraded server reached it.
        "fc64408d0239dcaaadd8566c5a2d71a7174356d9b466111f9a3016190020fe82",
        # Per-machine hidden folders, fresh and upgraded in place.
        "bfc5386ccc7def478a8ff8f9eb01dbd9a32e6b8d3c77d7a871acdde5bb582f34",
        "c499a49066e8111b6f6ef4e47e0327e1af514d8c77c0181c9fbc342b55df8026",
        # Owner sign-in and browser grants, fresh and upgraded in place.
        "2bcc3922f9e1a8f78e901fd526ab04da3680b10715e920095d6ae9f73be1887b",
        "35fdc7eb7816e1f73d9670c2ce9c5e711e7c98def769aefe0c21139f81dc05d9",
        # Digest events, member marks, and independent projector heads.
        "4476ad62d7b9f72885c509c5a416fc25dee597f99f748f9c19f6afbed21826c7",
        "5be4107585e6fef5cf626672dabee72230befed1b7c844336c9a926d77132a80",
        "34e76a842c4813b4de8dfa34c8f7557d8c696ef56a3cf3a67ecb4bd5ae275e2f",
        "f16237cea40f1be5f71af9a47f03f466a30eeacddd611e704851387af08da9c8",
        "1c9058dc2051fb75935f3684ad0b99ffbbd4ce858dfb13fef853973c85626d61",
        "247fd9a03430abdfdfaf6ececac73f9d28393917f2215e7f3401843de44e2029",
        "d75258d426380860d7f5ec55f1f29fd4190150aa940d9d0ca2b0f014a8790769",
        "34b84afb041a2882786f3a880d18b437c43bc958c81c380525ac7963647435d3",
        "53d569f9f23632029f4a2f027eb834be7f959bf95dbba829e899e745e5b8d9d2",
        # Operational lessons with graph consolidation, fresh, upgraded in place,
        # and both artifact-import storage boundaries.
        "c7649e1720f7f1b76c6a73079448a9ad3c589e329d9815f2ed9f477bd925feb7",
        "ae4db09460344d181ac41feb6260227d9e280eea54b417be7690f847f509a2e0",
        "e134305eaeaf09636a28dc9a6016863ba0662a7cba762e4237599c94d74c4961",
        "f6cbbe7bd4c324857d8c257ff1f8a6972e1aedafa9f5a6867a0865f1d312472c",
        # Pre-consolidation shape (pre-consolidation-v16-61f6fc1) as an upgraded
        # server reached it, missed when its era shipped.
        "2b754c67bf190e08d00b576a29dbfc7cfb6006db18961d7f9f41416388a29569",
        # Durable human-answer chat projection revisions, fresh and upgraded in place.
        "05024a3725beb284ccb5cf2b05b5e71d075db571ed1b38fcf427e4865e557cf7",
        "f2c94ee3b39dab4cc48086634075ccbe10635afe1043399173cbebf8260e6bfa",
        "5fbfe10a8f0306361623f31bf9cf45d54c772d27e84e1d49b957673f720b722b",
        "d5c06cc45a54dcc3817b5075148039ece21a9b84f65b98f95fce8463d5faef2d",
        # Human questions and their notification receipts, fresh and upgraded in place.
        "2add10d7e7cde73f1c655f240a5679cda9b18834644c8fc5b56f25ab431be72d",
        "0c08dcf1d945ccab8daad804ab586bb946b193824eae805b28ebe3470e764322",
        "62d2ef65952d9c9fd33652da6dd56df3b5f0d849dbaf46637424e331e06ece19",
        "65d6022a3e7e28a1c0278f3bd60e98af9acef4c42dc8070fd8d7c256aa3f96d0",
        "0d63563c127ccab2b1291464009400108912026d8323a204e5c3b33607c6dbf6",
        # Artifact edit lookup by origin episode, fresh and upgraded in place.
        "bafbf526e9d45c235c6402a4c1b55ef3c8336f5ca009608d57251fd0476548d8",
        "528fbfe96fbbe84bd778bd75c7714f976a9dff62526a5c94485e59c3b0decdb9",
        # RCP-owned artifact files and immutable report bindings, fresh and upgraded.
        "9289984bd08b23f8d5d9f487dff067848d951f10900e053f720613f10d1da044",
        "cf65fb3b1697cefe435320c947a6b49d2788935e96d25b494df7eabe1d1eb2b6",
        # Background artifact import receipts, fresh and upgraded in place.
        "d5deb791b41d8fb39944b5f65140037884279ce55f13313d35372044014a9a30",
        "a376cef6dbb644656c6bbb53f37c1e7aa5626c4f98fc5de3268a7e7bcd1b2fbf",
        # Notifications, fresh and historical graph_runs rebuild shapes.
        "9081439143959433cd437c8aab3fb7b7e559a64a675b75a4d21bf9c2442d4cf7",
        "5d43614c384c503556d2ae941b52098ef6c110d54abe2b9c5eb53b3dc34c4f70",
        "91b15bf1f86acba1a9e29d3ad2d222a568fc3ea1781bb09ade823f2d990ca9f0",
        "fc86f6048a4696bdab5b06771271a3651e7972432ad6f5b5ceefc3be40794426",
        "fb854eddda342b3d83507c3c8dd344cc635306b6a82b022382ed5c0dbdbf6f52",
        "bd813aa0f7161aa398433459f622c4d4d156e4a14c201d1b1cb3d1088a57b70f",
        "67ec363b621d9d8e3d0855c719d511e32b6d82733735cbb996c13b284d57105c",
        "742cd73108cb6cc8e23122ad8a1c18444c28ce572b3c2e16d4673365cec2f8a4",
        "ad6edcdd78df9b32ad11f6ff14e2f51ee68034f27f2a46dfe3840fb0a64926c1",
        "5b06cd734c8fd7cbd016e425955751407e61fa21b864a0a81d6585ca219e314e",
        "7e6988b524c0b3fdda1873ab5da4bd03664dd1ac9de1447b42fb2d74858b23ef",
        "87150f2308f7db67da7a3ceb3879c475830c560096b836df92df6a6fd43798fb",
        "3abf5220f328382d9abebe6091fd8f73daa634fb1e4bf1ed8993fc2b58f6005b",
        "2e5ba0c68eccff397619edb4f3bf8574b0002d89879a8095acfa001474da23f4",
        "d7530fb1961b8c0d002bc39b92b354e7d3f34681845beeef15caa62b5713132a",
        "46e5a2762be47bff427ae3e240dd61e7c8048c0c24f78c14e5595d749765a4b7",
        "198c440b01783e09952742b56efb2b1e4987e405e88e7a59707ab5896f60af69",
        "829a8ff118a7a676b2b05b7de5ab836c8108158930d3bc50c95a257798888686",
        "ee8e7875b3786940ef8570ebc0042ec24600ec9792c21f7af42265e4523a9d78",
        "0e76145bb3316c6b193792982f894b14c7c2f25ff85b2fa91f7e2d6cb6db8859",
        "a69f2c7990077b1ea150e6977f370bd5614e9711527662772c55acced0f98cf0",
        "192554f3171d2758042cafe337c0c76ca67496f72a6107b5fbd5aa6bebf54e63",
        "f79e61850320ad658571ea91fa543b8b36ac1c612446431d7848ff6f10c27aa8",
        "35a89ceb4cd6021dfd343f576d370ea5b3aae4237ffa22bd36821c532d1956ed",
        "e6dbd365780f41b9215a44a73dc7964dd09d9e558951318377203e5cd6d824e4",
        "17025e0e308d205392777308b1fc9a5d5f65a32a48879d66c77e61e4ec3e603f",
        "ca5d6cfb6e1a5513742e7d1e3f854af21165a4b1388ed64ecb5715166410f533",
        "8d0058d2d04e21e062808e2e04affed3f29bee56c62edc30f88684c911320374",
        # v0.3.5 release shape (pre-compute-jobs-v14-7d6546f), missed when its era shipped.
        "c49a8922bd0fee351f656333eafc183c5f2e6f65c95648b39e4f1ccf961b3c5e",
        # graph_runs.failure_kind: why a turn failed, so recovery can offer the
        # right next step instead of offering Retry for a revoked login. Two
        # shapes, because that migration rebuilds the table rather than altering
        # it: a fresh install writes the canonical text, and an install that
        # upgrades in place keeps the column order the rebuild produced. An
        # archive records the digest its server had when the backup was taken,
        # so leaving the upgraded shape out would refuse every existing
        # installation its own backups.
        "77dc37f966fdcad42c1fe7219f452aaf8a05c61da7e17cb2af4de935bdecba6c",
        "70f6364f20be6ce432be4ada6f9db62de11c54a1e9c1ff246a9b2d71e08cee1a",
        # episode_reports.display_title: the report's authored title, so the
        # artifact inventory names a report without reading its HTML. Added by
        # ALTER TABLE on both paths, so again one shape per graph_runs history:
        # a fresh install and an installation that upgraded in place.
        "b35f70af4a53d4bac03d7af45eca7ccb9ec2343460cae1b4810250979ab6077b",
        "2342bd789302cab58123ce9cfec4c39a2e2a92ac86ff7d8839327afac8d3ab8b",
        # Episode Stop provenance and lifecycle wake suppression, fresh and upgraded.
        "cebd2eeb1227eea61c56d9fc96c953e60a12902273ef79a3be76014cbfea1655",
        "54df9d9d1875cced1d511ebe2586df022959ae438a7c620e4eb3fe789a7aa429",
        # provider_readiness_snapshots: the credential-touching readiness answer
        # kept per executable version, so a restart runs only `--version`. One
        # CREATE TABLE on both paths, so a fresh install shares this shape with
        # a database that upgraded from the previous release; an installation
        # whose graph_runs kept the rebuilt column order has the second.
        "657bf07e3bdb4358fdb7d243a774d3596b2c91c9b65445b648e85426559484cc",
        "25b83f855aa94e284a3e41efd60b222977c3f3a5cea94a402bee35cfdcf127fa",
        # Agent task list indexes on graph_runs, fresh and upgraded in place.
        "8ea330738b081a038f99313df5387d73b93437a11c3f90f8f18b8765f6cff9c5",
        "6060e34cbafc7686da7b7bc0b3c2c20d7635568530bb08108b455c2f2bcfa8bb",
        # Separate scheduler/helper probe keys, fresh and upgraded in place.
        "f2ea827430563c4baf89aaa64b62df5bc56aca98fed98843c0581ad64698c4b9",
        "a740aa10daaf191482999132a03617f16429f47b8b923ef9a4976f6619dd3fa4",
        # Chat display (archive and title), fresh and upgraded in place.
        "ab05d5a356e78f8fac814b2b5d0d73d84fad1880373265878c44ee592f363d0f",
        "dfa7f6dbaeb5fe3cbe9073f8a62861f4c76fe6da58be5b48daa0ec7eb85478a8",
        # Per-user chat read markers and chat pins, fresh and upgraded in place.
        "2e9faec20d33214a6697f2c595c169af76d55ad33a6ebe5fed50369560fea185",
        "a89a5484892c392ee414a410cc132484c99791497ea15e80257a574b0d096ae1",
        # Space machine cards, fresh and upgraded in place.
        "0f0456bec7bb95895d5d7287684b03aa4b97c605fa36ef8fec17459948fbb967",
        "4c04efc71d0177fdb58875e26a4a77b61bef36a2e2253c30fc05aab8b41e9f62",
        # Episode isolation bindings, state, and pinned toggles after notifications,
        # fresh and upgraded in place.
        "4421379d13a17708e5594bb1377b14711cf12332d9746e29f6eb2901bf60d4fd",
        "473f00f8f63af906b60c8b95b2a9e0317bf2f449dbda47deee487ce4d0e851a9",
        "598c86fc19bc8e000f672c98b8b4c6e3997de6442a3d8850b9abf8f590ec7bce",
        "15dea614f53ae989598d25a14b0f53b2c5e30d6e911a36067b67f84a3155952c",
        "317f5262d33e0a6a915790fad72c20f4deab3c309225da72877bd3568a593f2a",
        "3c44edbdcfbbe998398afc9e82186a665e79c70b6de6e7ceb2d266687cdc1cfd",
        "6f6f0b7c6358989e50de80429f1b38e3260c3afbd9fae743bee9168f87a597d3",
        "77f0f9d6637bc2f66c42800b71ef55f4c837b658583301225c0cd3c7d009dbd1",
        "9343f02e8446279e4309612e4e6c8e8f2b467eae630ff12f92f4a6c6a30ea501",
        "96bcfcbb21dccb520c37bfafdab6b92d39860d60f45406e3b074ab085989de5f",
        "ad05bbfe9b93ec207b7ad43114bde02d943a8f5c7964fd6d961bc2a6d86287fc",
        "c4e553af3152bc6b1b2aac1a06dc0ea28db93f305d956eca89a0dfa64cf61016",
        "e6d235ed003bc18a7dd3566045c8904499ad9d9304b6c4fd85758850fb11438e",
        "f56c383af57ffcdd72920a79d4a4bba189297678f940e07b4531078c75b033d1",
        "fa6115afc5a1b63d49fb68fef0ed6dc4279d0cab09b0da5b729b3be13c025aee",
        "104c6dd483093edfb205b804c22de6e69348363d8d305c44481bd859f480c7ea",
        "27e30c1072d90d1a04eba4d38845f4b8276e8bc2741f57ed9f830f5e7d75286e",
        "4133a9507d94b9926b515e636603eb7a29f97c8d1cf20bca68fa2b19792f90fa",
        "48b87e24bac37c06e03a588700967cb064a8a711495532907c3e13792ff8599f",
        "549f58506f504db549b5bc0d74fd7c8d709591284608d13beac59136c3596b22",
        "55c20b79bef3cc1a5d5cc4304fb74de315b1be8cfcbce23b21a99115587f334c",
        "596a1b41b2138c099bc5957d645b383d4f7f660e8aa6320324945081772cf9ab",
        "8ac26ed94c654599a2f78a57f4d38792e12a4dfda07acee5395a5ef9d4b483dd",
        "90f9ddbe58303c0301b27b48a4ef9e7b45da7a804f802bc225419dba68fb915f",
        "9a687bbcb89691951114ad93324692228594e6fc865ce9e6ab7d31c9e40b8e0d",
        "cb24ad4d39f7a109a4c887a2de84d94712a73d40cf057467fa40b039ca53f8ab",
        "eb042659f510fed2641d5eca038050a563bbb8d814c886b6c0c68f25db121fb2",
        "f2608da86ba8542eb285bbcbf052646084dd5003d3557738034fba1887d69801",
        "0c9b1d6ec6d70786a22d32593086c403934e57a3bf41de5f519a3752c55720f4",
        "330888f1b2e85dace8ecb9f5dd2c51f9a7bb3ed55294a7e94e02ff726687e806",
        "335d87b6d4b2ea65fba89480836ae9158f092d4c9310ec35632c561f485ead1c",
        "3685bb89d5dc7918d52d150ab94b141a0bd45da28d0b96f2a0de3aa7dd878b06",
        "7a7b3eef0f9167e8c60e56908d70515330b09169414b0ed2b663ce058cdb2246",
        "a783dc4e2a3c9900155976aa58fcf724a46e17e88d8e2de683c7f00ab692ace9",
        "a79172dad95bcfdb1db71c91600d7afc3a838d1f1843ee4fc20f051744134df9",
        "b5a4bd5895fa299f526d842e82ca0c187623b55c27708ada24b9350134913596",
        "b8b20cb3b4258ce872ae1439c60ad82bd326f0e719e6819334d436c8778469b7",
        "d636e2ce73a961f23af7b1d251fa5acdd336507551294208c3a93d0e6c7f22c9",
        "dd200058325b6beac1e49aac5775ab4ca198b781f08e1120665cd4632d5b9d3d",
        "0455a5c6245793c058bfb618e440c666a466fe9936219964b145c30f50aa9a94",
        "1813f6aecd1f978ee640ec805ae084cb5a476a257c2a97a2c5a617b9b3e7d4f1",
        "2eb1b706a4e9e3be7e2bfaf89b8b832af8e81d5109ee2fab5678bc82460898c3",
        "36fba04a010ca7e76e64db712a5853e861c084cb9df7fdc9cf1bf59572a2c7b6",
        "38030e1e5765d33feeb5ba5413363f008291675ecafc3d6c3e8e9cf025987f6d",
        "3b9ae9e932e5d2df941c8fadbb2ed6ba306bc3f08d64e7aab23b6893a6f283b5",
        "6e03aa7bbc8d2fe7e8cbd6bcb92f5a7a6bf56650c5a44a2aee2545cbc87876fe",
        "a353a56c7624b46430a28c5b368e76d48513cd47dba64f8de9766421ee2fca93",
        "c613fe10fb702a1964bc8a5594c5a76bf4f9ce72c150988f4a1f22f07729fc86",
        "d3369e881d40bff9ad980fb1e582e66d71520f6e80286d2a1c2673432d9ffc31",
        "dcbb4c80e312e3487b9ed22f386b946e94f3420619c9531fe0aa6e6bd105ef32",
        "f5ec79131eb03886c9c71da234df05a13cccd7036cbc37acc122779236ad5407",
        "f70e1ec17903e2c8e1284b337f356891438501f4d666eb926771d9c83fce0354",
        "1903b03a77febbb2cb884918bb32b0f8ff87339b3727c76f6d570bd2cf3739c2",
        "20813d1d2f97ed7f0edcfc504307fcf0eff4e028cc55caf3a15364fd753d7a92",
        "2da32958cd15bedf2c0e68c277ae6d3d88268d4e844577dae65b1b542af6f335",
        "3dbfcae5515c78bd1956216b1f2ae09fc30f8326ce6906c6ccfcc420ddb6b594",
        "52054f3417e63a29ff9dd34a5aeb59382a1dfdf772971ec6b29c2fdd9e0846ab",
        "8589ae64ef8d427c7b142682cee967607e6af84e710fa1612b37311f2289d882",
        "8e9abec3f04965fa6d275fbc50a6b274b28b28e8f1462895e035e778844cc2b8",
        "9a82bbded1a897a0f4ac1753339ae00f54fd93d815c47102665fd5b5e8c41f29",
        "a3553ad7bfd5398778ce80f39590b439ae590377bff8779edd982e041873da59",
        "b2f59c8c9f09bcbbdb51aa3df7c69f8c12fd601984ee12182ca280468e86e85c",
        "bc8a4cf0dc4c71578a5cbaef8044f5c5c0a3b1b8e886a2da150c926cf2f2da44",
        "d1a63b759d4caceda2d383b27528015a90582d86382293de984de4cb9061ed9b",
        "f923d3bf2a4f862b104b4a8d90f73c570c6c9444dc776b2bda9f6e77db2cc2da",
        "12a16ddd922f91c408c84e94fd6423f27207d01956dbdcb0e0ddd17137172604",
        "16fde991da07fd0968170f17eec331dbd5e869a96cd8eed3b82ba2f6bf42fa18",
        "173cae586cfe0552b9ab0aafc41c0a2b69b767774dd8712ac6ec680d376f3ee5",
        "250375ddfa7629e8eaebc6048750f0ad26835017e3aa027966d4c3578f8964fc",
        "2cd2f8f6336278bb183a17fd3f64b8bee595fbd22be2418bddb94bdffbad9939",
        "49350e802d7bc22603890b3787734b7fadca0e0618c705c4d8c9063496f1b18c",
        "a35e016167f113a0a55d920b595df3125d844de6ece56231627f13bb083e1efc",
        "a8f88f05acc39ed134804bf2dcbb97fdcc94e1777016e8bf2a129540fc15adc3",
        "d331324ae15bc81217a64cdd99ad2c3757603770e5b50166004174dc0cc1e462",
        "d740c1fa2d3542069f054f2dde42bf0c1f16788ff4dc134ef62c4d5563f625f7",
        "d7ceb3e2f11d375856281a5e7dc1b3def01656dcc221065734c54f4221ea95b2",
        "e07999fc743fd6a4c9d068db9372bf82c7adea377dc145ce7e397a2ce427d2f2",
        "f90dc249bc8dc239398d8e90ac7f0945af71fc2088f7480cdd6b1607fb161378",
        "024920778a57395dd78c1ebafb2a60222565e84ca39ac9deac7102a0aefc6034",
        "37978d5e28c4f4f7163a2e9f2363a518f17bcd9ee93d168494b5b45990213377",
        "53b82752f46571f3c5523eb530b5d839dd10be71f02d122489b16579d493abb9",
        "56cef039d87529c352a1952770930b9e19ea342c679e9cb65fd71526d9b2543c",
        "5aa0ab0c71e4f1f1a6cab9cbb66efd761adf21161290a027fbae7d69b42676e2",
        "69c39da4b8be6c578a28d865e8133088658f6452f8c551b24544cc6600dde427",
        "6da116e8fad34d5fd0c9391ea71cc7c3c1917eb99cd2aa83a2c4c0b9e4dcb4d7",
        "831210e20c0eebf13a3c51de1a1ce6dd2e4b3ee8471fb0e32fe3afd6387d430f",
        "a835de2e1dd6318e3c98ba1728d3e0b14687338029d2c01a1018a8b321a06ed0",
        "b382cfdc99fae9f4dcb6d8eade1894f5276288375c565c07c5fef3a38aa6161f",
        "f92f82ac7a524f51cec22fec0946b5bea8f67b399d8d2f1537563241d85ee27b",
        "2179d3b08b4d58c27019ffee764d9a2b4b65c60155ccc74ef56085040647a69e",
        "3db06e547a40b304f16cbaf6a21fc2726769f2ae1582e556f3d5a9ef895a529e",
        "42522be77b9ffea13ddc759338c76551f0ee974cb4dee65ce6868a2ae6183119",
        "4e5319e02fcacb7868fce42fa40a02713d2fbb0f1bbabd5d6fefc44ef67f60ef",
        "527f8f76631ca28f74f1850608d6fb7192e2978c4fe6843e3e33b6b9c0b47c1a",
        "615ed45413e8971b87a033db9312b05bff7d2ceabc4af545cfbfeaa2a78e8582",
        "6aa4d3aaf6b32e365b24e4f446c06a5d665cdf03c2e718cab5f86853e869e432",
        "8e5d080711bd3ebd121794cbe53f765879b0ccf1b3a5ea0c8b913474aa607867",
        "963d3e2db5f3daff12c58f2cc92cd91478061c4826dee65512916aea53d90900",
        "abc0ff4e5f6f2c2ce286bdc877db37e0433d162eb52547c726d87ef656f7a4d0",
        "f5dabbcd96fffd36a91d1fad205b1a001d1d782307530770f0ccfc2a743de8ae",
        "0db41033fd6a11c79878da756b83ef4252cd37114e073753527fd8af59d9761c",
        "2d66bf557af05e41fb9f96bee238381a62a99c17fb5c6efb3b6475eb37a6704e",
        "303d7d912173ca501140c4b523f360bb61b17af2d3c62923244ed02a1cda47c1",
        "3993119263219cb6c9a0bee779a51b41b26d633524bd8c38add606291f82d43c",
        "5d3d3283af65ed173507502dbdedc0800ed0af668702dc3bffafc8b6b1101208",
        "713b5479e2f56aff7ee169410e39491d0e01f71eb48b8992f8b86d188799cb6c",
        "755141a8559fed7cf898dbd174c6a098a892ad8269cde0c8a761f964a355e1cc",
        "c32f2b8e356d63c1307412d7b11e716aa611e3a5e80d60a81cd20fc65c289043",
        "c8a60c749f421dc22e6463ed0d7fcef0490296a6c8ccdf48ee6f135e5972cf9d",
        "cc13bc2e1521b5b372e4e232561d597f0aadc46853549aaae0872b708b9513d6",
        "d28eddcac40294164e183a7722f1e224a96b54927f78c0c74db733ceb2a5f30a",
        "0362b1e3064baa531e4e6db1b6a65e012dbd79ac0fb1085227339592e41eef1b",
        "0c0d4fed27d5237d788478002c824d6a9b10933af8d931400965d3891bff560e",
        "3bcd6a11b18ef500623ad696d8dd9ba1185aad38e8e47b502de5d6ce4478bd98",
        "9b9cc723dd697fa5d1fc1b6fb7793af83708ce1b13009fd0353d4a1cff8d34a3",
        "a3cfbbdfe8087ed438c7349bea644a36d10bd23ef1a9735b96a3842232b45193",
        "ab8124225d2c6b974a41a94c7ee7ea4578ebfedb310ce6aea1b5f79693ccbb4d",
        "b1f79afb2fe4740af10ec276d17b904dfa30d87f70bf2a37aab26316d4e7dfb6",
        "c306d2c1bc3d0152245817c0040df0643b9d2e0cad5a9c15b4eb425cb5414796",
        "da891584a56acfcee2d9053761e80ac59b4a60d8cc68932c5baa23dc1eaeb516",
        "de9b624fd3f83f1eb63f04f1deaa8b0228c373caf46b08c57a088d2b2c38b607",
        "e1328248fe82ea5ff46c8e8ab5b9da80e29bd67e4330b1c85445aa370ff4ebe6",
        "1e5890b8bdd4df65cf5cb11c27f1c1071451b91248334e63e5b4a01efc5dbffb",
        "1fd72005bc34436b213fa37ebec35605cb1db1c0a85f85ec5df579ed71803afd",
        "368e464c5ba62073c4df7af4976879f0b5c2df246b195afe543bde34f91db4b9",
        "50d91a48e9de3c365223a0f044f31e8037f698fa7d6586ccf27320f06c4c7271",
        "9520fcb76d17c691fcd69ba7d6dcf65876539fdc803b8c12c24d9c4316f2b349",
        "adc2785528fed337ca535a7aaa4cdd013d7dfbf9da6951247d9e9c2a31d4542a",
        "d72b5e4ba95a6cde4c394d98cc9af848925a7780faa09420534d6b679c6191a1",
        "df936d222f2462c099fe1439b2c68571d8ea73706d085e9bc15b6673687607da",
        "e8d71ebe62b5cb3d6a762f4631ddc9a4eb3accb1c88c0fe3726c9aa01404deb1",
        "f15c2a2efdcb986b5f6138e1f7ecf6dc9f82f763c44b267c1f8b7ba726933be0",
        "f19fb0fe7d480432588f596e4bd7df68f2408c9a074234fffafcedf7b48aeaf8",
        "0e8a0a7312c77ddf984e309bc18e37ba3a81d0f130d3d9aab3fb8dcd6d0f08ac",
        "17170d6d733a1a40241eb1b986adfa9141f450ffcaed75281ce0d05324855565",
        "3c65cadd930f666afc4ecf95f452510f4e5981bcbf2681f75623fa78a88a1e8d",
        "5880333535ccea0969e421d1c3a4f3e996429354708213b1684db5183ed861d1",
        "59bdece3cd002bc1461ed009d46181700158e9564214942ece05f5b55ffaa3f5",
        "a173ec82a0ba6538662896d96449c7abe6f03c294449a7f6827c8c977ed9ccea",
        "a81eeab8dda0fd9eaca9cc57bfb3ae481c519a0c0d347fa65b5e69df085a52d5",
        "bd14158a53d4cb8a65874c7faf04b44bc191168d6c15872dee8cfbe6f4c48222",
        "d12cf06bbe10295da4e786ebc2566bccb174bdb3d77d4a6fa2122f940b321ba9",
        "d477506e782e3d2f6e529c44b266503d813fbf6fec8c631b79799325865677db",
        "d5b5e7ec20ab7be63fd2c8efb15c18aade5582f66ddf0ff2c00321b616009bcb",
        "3a13abfa994379144dbf69b04e91847b5983397d365cc683daaa9273125dd22d",
        "3fe2c1ff59ffd0e49d3dcf7d388c5a74773f972be38adb4c40e440675fab6923",
        "416308e4036580f361314e86d4509fdd0cd1e489ccf5966abdf750278c85c55d",
        "41b537b2d7f2a7467ef898a7eaf2cd7de799029c7020e6a3e60e8afe37368aa1",
        "4312e12a2caae2941b93cbd6af99c064757355c475809bbeac1a1363c2a51740",
        "6d5028b0d2656a23f7eb02f20d2c34c0d52f7244bbbd95e5e686d6600a237512",
        "7240146879c4d3b6c3e4bb64c9a64a7819d88c596cff4164d9855cb01fec0bab",
        "81708e45e48fee11d59834814629726473800a99598a8b64c6d6c22b5b74a3a6",
        "86e455e7660fa3b366b555a5fae84995a38fdd7c08cf482a260605f9b78d22a0",
        "a56e50759769b91825b0fe65b7968c091bf6a51ce816c70dc66fe7752f1446c8",
        "b9f0083d6dfe6d95e4a8f7b10cfd60ca1b012372ee4133ed3e591428420a2f2c",
        "ed7eb8fee2d5b701b9cefc4e4ccf4ba82101b9fa84c07cfa6a8874f27a7ea045",
        "f76df270a3f19a29a9c7a01105bef5e59c4b1d75bdaec836487dce939a9b6eac",
        "1d61cb36b5698e0c811933374c86638c29fad36ff9862567e565fbed68a66e1a",
        "2dc7076f918f8270c1266708b9255aa8907f6941558109a0777fcc25af413a76",
        "3e884d6b89c9370d621a7436f7bc7e0f3d471bfd5c8abc9b904cd267353f5cd5",
        "5a44f4e6c80bcf27ae259f77052b93510d6c8e7ae5c1c78a851e1786e1be55a8",
        "840af7b3c43ed2f4fb40156e77afb0b1b62e4295d8df49e718e04d53ed27e9c8",
        "8680f093b78645e307ca1f4b73db7bdf880b910f505235dd47933ff2c9b935f7",
        "910cd191ea02b6e5f86eec84db9d4994cff45b8ba3be50be23e2be99cca3424d",
        "bd9903c4d0bd9f9e8337a6571d12271e542595c1788754d0088577890a8903c7",
        "c0d75a4be94b4c566ba796202041797ed98b33712b215519b369857edfaf5405",
        "c353bd4a88f1c2284efc1d35189a65742767352193b798deb57bd1d55fc5679d",
        "c53c81f913181c4fc7ded25854d87779c1ef9b17677e8ae51bbde1ecdd8e1eb2",
        "d40a275bb1c2dee8c4320cb0dc6df586d82df8210f272fa1c8ac6d7535e6fdc0",
        "f3be944d971553aca242f03d03157672b983290373b31f29a4bbff4050f5c913",
        "25bca42285064d50b3dae09a2a57a1224dbdc7214c1b1e5eadd93727e4781a0e",
        "2aaec5d59cc8fb2876519d31d04a9b2b705f0c1dddb7d270eadb89f0a93071a0",
        "44d8b0f16b0ce82ae64ca07c2d6990b59aa27a18a0c29ae442cd0033215031cd",
        "4f4fb9ae3a5fc00904aab7ecf19e5aaca1e51df992c6e264f4d4dffea1428a62",
        "572488447395eb8e4a021b69ae91938f0128edd981d4f30fe6e86876d3f5b6fa",
        "5c89bc4bf814522da1a6580559a76a2c9b8cc8af2f0019a1e03de913c1ba1209",
        "5dcbf992e567d2385861d3194558dedce58c71d8dd1bfc01c74e577f0c8b4ed2",
        "ae0e8c6d120e2ea3ecb2c875aece350f5b0d7458be3d87a5327bbf5a57653d9a",
        "ae92c12c767a73877402077616b70aa80e714c182655fa37c5c69a490151b3e5",
        "af2438b48e736201d3996f284722fa772733b6752fc986787875068de96afeeb",
        "d5b240f1015bb0b3dace7d404794a12961232886de35cea692400d2ff193f763",
        "dde0196df886a5b45bf989a3387b3b363c43bc1694ccecfa5ed480f7185c28d5",
        "e900b061ddb82293017a5ea68fc7b1dc286b1366f3e91dc8407b60eb012b26ed",
        "1a16b2a742d1a5e06463d95342e22a8b99a674563b4bb016a0a32c3b796a2ee0",
        "26699b5c58dda4ac0977845548bbc24c52754e4e839e3925efdd03603dce0a6a",
        "345486576bb0c7ae5a19afe9ade5622011b26a594b0ae32046aa9be325710787",
        "3ce17d5fe6bb3427bec7c9ea03d41075f0dc780ab95d7db63b9f9a3550274124",
        "466f5958275fa8b043017627196fbe865068d898b2e6de0c007366acd1132b0f",
        "876655a84d244e8402dc0b82e2c3438b0c952dae98b98f64cef5d0ac34431127",
        "98210b84a0407b03e93547733d902a0279606f323effa751a07472d146527a32",
        "a2c22b27c93b42f4b76425ea0191a0587abca58b7fd5f3c73899ff5186455be2",
        "cf4bc535ff994aa3596db102382a5bdc7b292f7094f3d82130473a35a1490040",
        "dbd3f52e0434c310fa96901591d32e14cb6ac78eb17a2aa51867310a1a2e2b0a",
        "e9930325cc211ffadd25735c41b59f4277e703944df2f5746040f5c2cea15570",
        "02ff5522104b692353ca53aac0e22352bc13d5f1b98c1949d18f8ebc5e852367",
        "20a3257e4d8cc1e4e0ac088dfd2d9fbb683580e936252223e87906dab024abea",
        "2516a6298ba4efe6d0cd7c2a511b5531e135c3f27bfe4e639a155b5be73f02a5",
        "3ef1119b4e2ee426e033e36aa6657de79406c67efca1151852f2de8de1d111b9",
        "73c256278ba2e7fd22f936bf2eca3c174d0c60eff33835f95a1b8a98589d6171",
        "9c0ff2f22431aa98249f97740b296cfa43ce91ceac733fbcdb93756bf531b572",
        "c525ac3cbb4ddb6011d496f113d05ba6ff355a0bb4a0a92b498514c774159b00",
        "c68f0a3275e5bc7736bbf2d486c6101fb33a6c19734c25239a64dbe37c6cdbe3",
        "cda86ffcda488b8fa1b788e3dbc67a991289f06fbfee18941ca7f6b0f8c0c171",
        "d7085dcdf57e6c6de609ed29ae7a541ea6a353e99b7bc8df0cacb6316eed2ca7",
        "ed5b08400de0b67db5df571af83ce93580af6f3e15b59cebbdbe855a9aa30c3e",
        "0f496443463d83526f6a7d0b764781e24734307fa5a7b1649f6c78c421cad7b3",
        "145ff17d2aeb59c5acf489098a739717d083b26da310d90bf2136621a0f49903",
        "249fe8c9b57cbac784875c3e7e471fa4767985c8518a3b4a9bc8da5d3c931f2e",
        "30ceff06558097661ccc5f00cfbbb4df13c00d937ac19ba3fe4d0154473dc14b",
        "4897f08c993bb5e1196a48c7cace5de99bebe3a9aa85115eb966dd4c4b99b994",
        "510cb96ff9d2663496441bf7492cd7973fccf55113d5231977009f7b7209bda9",
        "5e0b9443377a0563d1647c65c8780952e010c5ea15c7e94690479b467005183f",
        "61a1bbcc78431e72da8f34ccc65a1ee08820819a26de3e2acfa218420e45a0b2",
        "944e7d909b945c9353b7ea357bc2fd6667b4342c9695e0a44a3fce678ad02570",
        "b5f47c5b37090600d57eed1e0d9d83657e06506da094ddbf68d54cc27eaccf66",
        "c6d4ed4d49792ce4ba40d00d534a124a31d28ebb57d54b1c903d5c6a4956570f",
        "077398d28be10ce721ae34a4fff51d3442b0be8a1c48c78a28598cd6fa40c64c",
        "2b056dd8ad3a67377b55640c5a9157a80c8930e56036f50c449a0f18cb11c186",
        "3b0a04021496867878b57f4cf0584d4ff929e2b8227e77312ba61f96c4cd8385",
        "3cf1e6cc858cc317e462ea622221c4753adddc57bfc0a412e46866bcc9a0f710",
        "5cad021e06c8daa41cc6232134fe7c464b3af36ee7aa38c70cc073f1aa744a02",
        "84249aa56db5df21a161ad5784ca81a907a6a64dec1844bdd6e6a38cb23478de",
        "8a8d814111bcd99e0ce184c885da1218c285559b00ab5dd7c297ade8c211aacb",
        "923580e96190b1d68a728352bc723d98302e49ac46e234834a9c2c5e612a8f26",
        "97cf2eca4af3026ba99bcdf72858e9fd3a8ac9af0f483005002cf777842a8331",
        "a3f63575ebb93d9ad412f1a7afe52bba4202b19705f724c1713d89140415c3f1",
        "b42d5b278ce2aec287214132d0b12902704e6df2be3fad7499048b1ff6b27923",
        "d2363138d9aeb1980ddbcb388a30b78fc122ba03f79f81949b0d961989b14549",
        "d760cf481e1b495c409c1fa3cc8cbc8fa9ab0da4060bf84bb7827961b366e15b",
        "059a17a254cf33ed42a8b8c46a8ee75ff9734bb0db1e7facfa1e3937b6e5859a",
        "0ae4f7b32eef3282d41af36b8d08527aa33d9d407266ed474292333e77017721",
        "19fe4d2905e3b52edd7a363d7edcff511a1ba12d48cfbfd0852693affc9f883d",
        "34c1eaf9779b976d47ad3fcb46f1e0869af2506ca826ff99fecdda41bb62258a",
        "3dbc04e408e31d5b3067f1bee09366b58dfef98c08ed814ad410ee7d08a1495a",
        "5cdd69cbcdc6749b7d35cf4e452e591cf556b794a34ed709770cf0ffb23bb95b",
        "7a751c64dcd44bf507cd230555e5d34a2c88a8b570328044175551b5d8b1ad7c",
        "a577c96a5267e90b7010f9b46dbe5bce74de3b741a3bc1c6a715df983d6e816f",
        "afbbe200e02d2529fd95a63d8081a6132a88cf8c309f15828802db73004a9b9f",
        "cba2ccb9d0e48e77237d8644f0b65528922efaf501e5458e465735eea92ac941",
        "d30f6a85ec52b9b38ef6349bbc7d6013d7fdaca8e9f614bb63d80652fc6f0888",
        "eb9f333741b4d4b2cc916301c5f4af4d5a546a8410145988f7633d31d48312db",
        "fca93e6deb6eed80ebd09c5d8e2392b9d91d70728ee8f093006e7d06dfb6c9cb",
    }
)

_SHA256 = frozenset("0123456789abcdef")
_FULL_COMMIT = frozenset("0123456789abcdef")
_OPENSSH_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")


class RestoreRefused(RuntimeError):
    """A restore stopped without making ambiguous target state serveable."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _digest(value: str, *, label: str) -> str:
    if len(value) != 64 or any(character not in _SHA256 for character in value):
        raise ValueError(f"{label} must be lowercase SHA-256")
    return value


class RestoreRepositoryRecovery(_StrictModel):
    project_id: str
    repository_alias: str
    machine_id: str
    state: Literal["key_started", "key_ready", "checkout_ready"]
    source: Literal["github", "server_only"] = "github"
    deploy_key_label: str | None = None
    deploy_public_key: str | None = None
    public_key_fingerprint: str | None = None
    probed_commit: str | None = None
    central_root: str | None = None
    repository_path: str | None = None
    checkout_disposition: Literal["request_created", "reused_existing"] | None = None
    checkout_commit: str | None = None

    @field_validator("project_id")
    @classmethod
    def validate_project_id(cls, value: str) -> str:
        try:
            parsed = uuid.UUID(value)
        except (AttributeError, ValueError) as exc:
            raise ValueError("restore repository project id must be a canonical UUID4") from exc
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError("restore repository project id must be a canonical UUID4")
        return value

    @field_validator("deploy_key_label", "deploy_public_key")
    @classmethod
    def validate_key_text(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        if (
            not value
            or len(value) > 16 * 1024
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
        ):
            raise ValueError(f"restore {info.field_name.replace('_', ' ')} is invalid")
        return value

    @field_validator("public_key_fingerprint")
    @classmethod
    def validate_fingerprint(cls, value: str | None) -> str | None:
        if value is not None and _OPENSSH_FINGERPRINT.fullmatch(value) is None:
            raise ValueError("restore public-key fingerprint is invalid")
        return value

    @field_validator("probed_commit", "checkout_commit")
    @classmethod
    def validate_commit(cls, value: str | None, info) -> str | None:
        if value is not None and (
            len(value) != 40 or any(character not in _FULL_COMMIT for character in value)
        ):
            raise ValueError(f"restore {info.field_name.replace('_', ' ')} is invalid")
        return value

    @field_validator("central_root", "repository_path")
    @classmethod
    def validate_optional_path(cls, value: str | None, info) -> str | None:
        return (
            None
            if value is None
            else _absolute(value, label=f"restore {info.field_name.replace('_', ' ')}")
        )

    @model_validator(mode="after")
    def validate_progress(self) -> RestoreRepositoryRecovery:
        key_fields = (
            self.deploy_key_label,
            self.deploy_public_key,
            self.public_key_fingerprint,
        )
        checkout_fields = (
            self.central_root,
            self.repository_path,
            self.checkout_disposition,
            self.checkout_commit,
        )
        if self.source == "server_only":
            if (
                self.state != "checkout_ready"
                or not all(checkout_fields)
                or any(key_fields)
                or self.probed_commit is not None
            ):
                raise ValueError(
                    "server-only restore requires checkout proof without GitHub authority"
                )
            return self
        if self.state == "key_started" and any((*key_fields, self.probed_commit, *checkout_fields)):
            raise ValueError("a restore key-start receipt cannot claim later effects")
        if self.state in {"key_ready", "checkout_ready"} and not all(key_fields):
            raise ValueError("a restore key-ready receipt requires its complete public proof")
        if self.state == "key_ready" and any(checkout_fields):
            raise ValueError("a restore key-ready receipt cannot claim a checkout")
        if self.state == "checkout_ready" and (
            self.probed_commit is None or not all(checkout_fields)
        ):
            raise ValueError("a restore checkout receipt requires every checkout proof")
        if self.checkout_commit is not None and self.checkout_commit != self.probed_commit:
            raise ValueError("restore checkout and write-probe commits differ")
        return self


RestoreOldAuthorityDisposition = Literal[
    "old-machine-destroyed", "old-machine-fenced-and-credentials-revoked"
]


class RestoreMemberRosterEntry(_StrictModel):
    member_id: str
    display_name: str | None = Field(default=None, max_length=240)
    active_token_ids: tuple[str, ...] = Field(max_length=MEMBER_REMOVAL_PREVIEW_MAX_ITEMS)

    @field_validator("member_id")
    @classmethod
    def validate_member_id(cls, value: str) -> str:
        parsed = uuid.UUID(value)
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError("restore member id must be a canonical UUID4")
        return value

    @field_validator("active_token_ids")
    @classmethod
    def validate_token_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or value != tuple(sorted(set(value))):
            raise ValueError("restore member authority requires sorted active token ids")
        for token_id in value:
            parsed = uuid.UUID(token_id)
            if parsed.version != 4 or str(parsed) != token_id:
                raise ValueError("restore token id must be a canonical UUID4")
        return value


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def restore_old_authority_boundary(
    manifest: BackupArchiveManifest, cards: Mapping[str, SpaceMachineRecord]
) -> str:
    """Digest the archived deploy keys and the routes, read from the archived cards."""

    repositories = []
    routes = []
    for project in sorted(manifest.projects, key=lambda item: item.project_id):
        if project.status != "captured" or project.recovery is None:
            continue
        repositories.extend(
            {
                "project_id": project.project_id,
                "alias": repository.alias,
                "deploy_key_label": repository.deploy_key_label,
                "public_key_fingerprint": repository.public_key_fingerprint,
            }
            for repository in sorted(project.recovery.repositories, key=lambda item: item.alias)
        )
        routes.extend(
            {
                "project_id": project.project_id,
                "machine_id": machine.machine_id,
                "host": cards[machine.machine_id].host,
                "os_account": cards[machine.machine_id].os_account,
            }
            for machine in sorted(project.recovery.machines, key=lambda item: item.machine_id)
        )
    return _canonical_sha256(
        {
            "captured_at": manifest.captured_at.isoformat(),
            "installation_id": manifest.installation_id,
            "source_deploy_key_label": manifest.source_deploy_key_label,
            "source_public_key_fingerprint": manifest.source_public_key_fingerprint,
            "repositories": repositories,
            "remote_routes": routes,
        }
    )


def restore_member_roster_boundary(
    captured_at: datetime,
    members: tuple[RestoreMemberRosterEntry, ...],
) -> str:
    return _canonical_sha256(
        {
            "archive_captured_at": captured_at.isoformat(),
            "members": [item.model_dump(mode="json") for item in members],
        }
    )


def detach_restore_database(
    database: Path,
    *,
    confirmed_by: str,
    detached_at: datetime,
    restored_memory_projects: Collection[str] = (),
) -> None:
    with closing(AppStore(database)) as store:
        store.detach_restored_lifecycle(
            diagnostic=(
                "This operation was captured by a replacement-server archive and cannot resume on "
                "the restored machine."
            ),
            confirmed_by=confirmed_by,
            detached_at=detached_at.isoformat(),
            restored_memory_projects=restored_memory_projects,
        )
    _verify_sqlite_integrity(database)


class _RestoreArchiveStream(io.BufferedReader):
    def read(self, size: int = -1) -> bytes:
        # tarfile otherwise allocates one unbounded PAX/long-name header before
        # the application can validate its declared regular-file inventory.
        if size < 0 or size > BACKUP_RECEIPT_MAX_BYTES:
            raise RestoreRefused("Restore archive metadata exceeds its read bound.")
        return super().read(size)


def _extract_verified_archive(
    plaintext: Path,
    payload_root: Path,
    *,
    expected_uid: int,
    expected_gid: int,
) -> tuple[BackupArchiveManifest | LegacyBackupArchiveManifest, str]:
    payload_root.mkdir(mode=RESTORE_DIRECTORY_MODE)
    os.chown(payload_root, expected_uid, expected_gid)
    try:
        with (
            _RestoreArchiveStream(io.FileIO(plaintext, "rb")) as stream,
            tarfile.open(fileobj=stream, mode="r:") as archive,
        ):
            manifest_member = archive.next()
            if manifest_member is None or manifest_member.name != "manifest.json":
                raise RestoreRefused("The restore archive does not begin with its manifest.")
            _require_regular_archive_member(manifest_member)
            if manifest_member.size > BACKUP_RECEIPT_MAX_BYTES:
                raise RestoreRefused("The restore archive manifest exceeds its size bound.")
            manifest_stream = archive.extractfile(manifest_member)
            if manifest_stream is None:
                raise RestoreRefused("The restore archive manifest cannot be read.")
            manifest_bytes = manifest_stream.read(BACKUP_RECEIPT_MAX_BYTES + 1)
            try:
                manifest = read_backup_archive_manifest(manifest_bytes)
            except ValueError as exc:
                raise RestoreRefused(
                    "The restore archive manifest is invalid or unsupported."
                ) from exc
            canonical_manifest = canonical_backup_manifest_bytes(manifest)
            if manifest_bytes != canonical_manifest:
                raise RestoreRefused("The restore archive manifest is not canonical.")
            manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
            entries = {
                entry.archive_path: entry
                for entry in (
                    manifest.sqlite_snapshot,
                    *artifact_backup_entries(manifest.artifact_inventory),
                    *manifest.app_data_files,
                    *(item for project in manifest.projects for item in project.files),
                    *(item for capture in manifest.imported_sources for item in capture.files),
                )
            }
            seen: set[str] = set()
            while (member := archive.next()) is not None:
                _require_regular_archive_member(member)
                entry = entries.get(member.name)
                if entry is None or member.name in seen or member.size != entry.size_bytes:
                    raise RestoreRefused(
                        "The restore archive contains an undeclared, repeated, or resized member."
                    )
                destination = payload_root.joinpath(*PurePosixPath(member.name).parts)
                destination.parent.mkdir(parents=True, exist_ok=True, mode=RESTORE_DIRECTORY_MODE)
                _chown_tree_parents(destination.parent, payload_root, expected_uid, expected_gid)
                descriptor = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o400,
                )
                digest = hashlib.sha256()
                size = 0
                source = archive.extractfile(member)
                if source is None:
                    os.close(descriptor)
                    raise RestoreRefused("A declared restore archive member cannot be read.")
                try:
                    while True:
                        chunk = source.read(BACKUP_COPY_BUFFER_BYTES)
                        if not chunk:
                            break
                        digest.update(chunk)
                        size += len(chunk)
                        view = memoryview(chunk)
                        while view:
                            written = os.write(descriptor, view)
                            if written <= 0:
                                raise OSError("short restore member write")
                            view = view[written:]
                    os.fchown(descriptor, expected_uid, expected_gid)
                    os.fchmod(descriptor, 0o400)
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                if size != entry.size_bytes or digest.hexdigest() != entry.sha256:
                    raise RestoreRefused(
                        "A restore archive member does not match its declared hash."
                    )
                seen.add(member.name)
            if seen != set(entries):
                raise RestoreRefused("The restore archive omits declared files.")
    except RestoreRefused:
        raise
    except (OSError, tarfile.TarError) as exc:
        raise RestoreRefused("The decrypted restore archive is unsafe or unreadable.") from exc
    _fsync_tree(payload_root)
    return manifest, manifest_sha256


def _require_regular_archive_member(member: tarfile.TarInfo) -> None:
    path = PurePosixPath(member.name)
    if (
        not member.isreg()
        or path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or member.mode != 0o400
        or member.uid != 0
        or member.gid != 0
        or member.mtime != 0
    ):
        raise RestoreRefused("The restore archive contains an unsafe or unsupported member.")


def _database_schema_sha256(path: Path) -> str:
    uri = f"{path.resolve(strict=True).as_uri()}?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as connection:
        return database_schema_sha256(connection)


def _verify_sqlite_integrity(path: Path) -> None:
    uri = f"{path.resolve(strict=True).as_uri()}?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RestoreRefused("The restored SQLite candidate failed integrity_check.")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise RestoreRefused("The restored SQLite candidate failed foreign_key_check.")


def _hash_regular_file(path: Path, *, expected_uid: int | None = None) -> tuple[str, int]:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    digest = hashlib.sha256()
    size = 0
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode) or (
            expected_uid is not None and before.st_uid != expected_uid
        ):
            raise RestoreRefused("A restore input is not one owned regular file.")
        while True:
            chunk = os.read(descriptor, BACKUP_COPY_BUFFER_BYTES)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        after = os.fstat(descriptor)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            raise RestoreRefused("A restore input changed while it was being verified.")
    finally:
        os.close(descriptor)
    return digest.hexdigest(), size


def _chown_tree_parents(path: Path, root: Path, uid: int, gid: int) -> None:
    current = path
    while current != root:
        os.chown(current, uid, gid)
        os.chmod(current, RESTORE_DIRECTORY_MODE)
        current = current.parent


class RestorePrepareRequest(_StrictModel):
    version: Literal[1]
    data_dir: str
    output_dir: str
    plaintext_path: str
    plaintext_sha256: str
    recipient_fingerprint: str
    source_commit: str
    preparation_id: str
    detached_at: datetime
    confirmed_data_dir: str
    confirmed_by: str = Field(min_length=1, max_length=400)
    old_authority_disposition: RestoreOldAuthorityDisposition | None = None
    confirm_old_authority: str | None = None
    confirm_member_roster: str | None = None
    remove_stale_member: str | None = None
    progress: tuple[RestoreRepositoryRecovery, ...] = ()
    resume_argv: tuple[str, ...] = ()
    previous_roots: tuple[dict[str, str], ...] = ()

    @field_validator("data_dir", "output_dir", "plaintext_path", "confirmed_data_dir")
    @classmethod
    def path(cls, value: str) -> str:
        return _absolute(value, label="restore preparation path")

    @field_validator("plaintext_sha256", "recipient_fingerprint")
    @classmethod
    def digest(cls, value: str) -> str:
        return _digest(value, label="restore preparation digest")

    @field_validator("source_commit")
    @classmethod
    def commit(cls, value: str) -> str:
        if len(value) != 40 or any(c not in _FULL_COMMIT for c in value):
            raise ValueError("restore requires a full selected commit")
        return value

    @field_validator("preparation_id")
    @classmethod
    def identity(cls, value: str) -> str:
        parsed = uuid.UUID(value)
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError("restore preparation identity must be canonical UUID4")
        return value

    @field_validator("progress")
    @classmethod
    def unique_progress(cls, value: tuple[RestoreRepositoryRecovery, ...]):
        keys = [(item.project_id, item.repository_alias) for item in value]
        if len(keys) != len(set(keys)):
            raise ValueError("restore progress repeats a repository identity")
        return value

    @field_validator("previous_roots")
    @classmethod
    def previous_root_paths(cls, value: tuple[dict[str, str], ...]):
        live = []
        for root in value:
            if root.keys() != {"live", "payload"}:
                raise ValueError("restore previous root fields are invalid")
            for path in root.values():
                _absolute(path, label="previous root")
            live.append(root["live"])
        if len(live) != len(set(live)):
            raise ValueError("restore previous roots repeat a live path")
        return value

    @field_validator("detached_at")
    @classmethod
    def timestamp(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("restore detachment time requires a timezone")
        return value


def _operator_reply(
    request, manifest, members, cards, *, message, progress=None, actions=None, extra_fields=()
):
    import json

    from rcp.server_ops.models import (
        SERVER_CLI_MAX_FIELD_CHARS,
        SERVER_CLI_MAX_FIELDS,
        NonsecretField,
    )

    values = {
        "old_authority_boundary": restore_old_authority_boundary(manifest, cards),
        "member_roster_boundary": restore_member_roster_boundary(manifest.captured_at, members),
        "archive_captured_at": manifest.captured_at.isoformat(),
    }
    fields = [NonsecretField(name=name, value=value).model_dump() for name, value in values.items()]
    inventories = {
        "source_authority": {
            "deploy_key_label": manifest.source_deploy_key_label,
            "public_key_fingerprint": manifest.source_public_key_fingerprint,
        },
        "repositories": [
            r.model_dump(mode="json")
            for p in manifest.projects
            if p.recovery
            for r in p.recovery.repositories
        ],
        "machines": [
            {
                **m.model_dump(mode="json"),
                "host": cards[m.machine_id].host,
                "os_account": cards[m.machine_id].os_account,
            }
            for p in manifest.projects
            if p.recovery
            for m in p.recovery.machines
        ],
        "members": [m.model_dump(mode="json") for m in members],
    }
    for name, inventory in inventories.items():
        text = json.dumps(inventory, sort_keys=True, separators=(",", ":"))
        for index, start in enumerate(range(0, len(text), SERVER_CLI_MAX_FIELD_CHARS), 1):
            fields.append(
                NonsecretField(
                    name=f"{name}_{index:02}",
                    value=text[start : start + SERVER_CLI_MAX_FIELD_CHARS],
                ).model_dump()
            )
    fields.extend(field.model_dump() for field in extra_fields)
    if len(fields) > SERVER_CLI_MAX_FIELDS:
        raise RestoreRefused("Archived authority exceeds the bounded operator review surface.")
    return {
        "version": 1,
        "status": "operator_action_needed",
        "diagnostic": message,
        "progress": [
            item.model_dump(mode="json")
            for item in (progress if progress is not None else request.progress)
        ],
        "actions": actions
        or [
            {
                "kind": "external",
                "instruction": "Either permanently destroy the archived server, or fence it and revoke every archived source/repository deploy key, SSH grant, and provider login. Review retained members and remove known stale members before confirming both exact boundaries.",
            }
        ],
        "fields": fields,
    }


def _recovery_machine(archived, cards):
    """The archived checkout machine, routed by its card in the archived space."""
    from rcp.server_ops.layout import DEFAULT_SERVER_LAYOUT, MachineRoute

    route = MachineRoute.of(cards[archived.machine_id], archived.resolved_central_root)
    if route.location == "local" and (
        route.os_account != DEFAULT_SERVER_LAYOUT.service_account
        or route.central_root != str(DEFAULT_SERVER_LAYOUT.projects_root)
    ):
        raise RestoreRefused("Archived local checkout target differs from this installation.")
    return route


def _recover_adopted(checkouts, machine, repository, saved):
    """Re-adopt a Git folder at its recorded path; restore never creates one."""
    import json

    from rcp.server_ops.backup_checkout import _remote_checkout_source

    recorded = saved.checkout_commit if saved is not None else repository.git_commit
    result = checkouts._target(
        machine,
        (
            "python3",
            "-c",
            _remote_checkout_source(),
            "inspect",
            machine.os_account,
            repository.resolved_path,
            recorded,
        ),
    )
    if result.returncode != 0:
        raise RestoreRefused(
            f"The adopted folder {repository.resolved_path} is missing or lost its recorded commit."
        )
    payload = json.loads(result.stdout)
    commit = payload.get("head")
    if payload != {
        "account": machine.os_account,
        "repository_path": repository.resolved_path,
        "head": commit,
        "recorded_commit": recorded,
    } or not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
        raise RestoreRefused("The adopted folder proof changed.")
    return recorded


def _recover_server_only(checkouts, machine, repository, saved, archived_research):
    import json

    from rcp.server_ops.backup_checkout import _remote_checkout_source

    result = checkouts._target(
        machine,
        (
            "python3",
            "-c",
            _remote_checkout_source(),
            "restore-server-only",
            machine.os_account,
            machine.central_root,
            repository.resolved_path,
            saved.checkout_commit if saved is not None else "",
        ),
    )
    if result.returncode != 0:
        raise RestoreRefused("The server-only replacement checkout could not be verified.")
    payload = json.loads(result.stdout)
    account_home = payload.pop("account_home", None)
    commit = payload.get("head")
    if payload != {
        "account": machine.os_account,
        "repository_path": repository.resolved_path,
        "head": commit,
        "recorded_commit": saved.checkout_commit if saved is not None else commit,
    } or (saved is not None and commit != saved.checkout_commit):
        raise RestoreRefused("The server-only replacement checkout proof changed.")
    if (
        not isinstance(account_home, str)
        or not isinstance(commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
    ):
        raise RestoreRefused("The server-only replacement proof is incomplete.")
    checkouts.verify_recovery_research(
        machine,
        repository.resolved_path,
        account_home=account_home,
        central_root=machine.central_root,
        archived_research=archived_research,
    )
    return commit


def _record_restored_checkout_proofs(store, data_dir, capture, progress):
    from rcp.provisioning_repositories import effective_repositories
    from rcp.server_ops.backup_models import BackupRecoveryRepository
    from rcp.server_ops.backup_recovery import record_replacement_proofs

    recovery = capture.recovery
    repositories = effective_repositories(
        store.project(capture.project_id),
        store.completed_project_provisioning_requests(capture.project_id),
    )
    provisioned = recovery.model_copy(
        update={
            "repositories": tuple(
                BackupRecoveryRepository(
                    alias=r.alias,
                    repository=r.repository,
                    machine_id=r.machine_id,
                    resolved_path=r.resolved_path,
                    git_commit=r.git_check.commit,
                    deploy_key_label=r.git_check.deploy_key_label,
                    public_key_fingerprint=r.git_check.public_key_fingerprint,
                    adopted=r.existing_path is not None,
                )
                for r in repositories
                if r.resolved_path is not None and r.git_check.commit is not None
            )
        }
    )
    replacements = {r.alias: r for r in recovery.repositories}
    for saved in progress:
        if saved.project_id != capture.project_id:
            continue
        repository = replacements[saved.repository_alias]
        if saved.state != "checkout_ready" or (saved.source == "server_only") != (
            repository.repository is None
        ):
            raise RestoreRefused("Restored repository proof has an inconsistent source or state.")
        replacements[saved.repository_alias] = repository.model_copy(
            update={
                "git_commit": saved.checkout_commit,
                "deploy_key_label": saved.deploy_key_label,
                "public_key_fingerprint": saved.public_key_fingerprint,
            }
        )
    record_replacement_proofs(
        data_dir,
        provisioned,
        recovery.model_copy(update={"repositories": tuple(replacements.values())}),
    )


def _recover_repositories(request, manifest, previous_store, members, cards):
    from rcp.projects import inspect_backup_project_registration
    from rcp.server_ops.backup_checkout import verify_checkout_identities
    from rcp.server_ops.git_credentials import (
        GitCredentialManager,
        restore_deploy_key_operator_step,
    )
    from rcp.server_ops.layout import DEFAULT_SERVER_LAYOUT
    from rcp.server_ops.project_checkout import ProjectCheckoutManager

    credentials = GitCredentialManager(DEFAULT_SERVER_LAYOUT)
    checkouts = ProjectCheckoutManager(DEFAULT_SERVER_LAYOUT)
    progress = list(request.progress)
    for capture in manifest.projects:
        if capture.status != "captured":
            continue
        recovery = capture.recovery
        assert recovery is not None
        existing = None if previous_store is None else previous_store.project(capture.project_id)
        if existing is not None:
            assert previous_store is not None
            existing_cards = previous_store.space_machines()
            registration = inspect_backup_project_registration(
                existing,
                store=previous_store,
                data_dir=Path(request.data_dir),
                provisioning_requests=previous_store.completed_project_provisioning_requests(
                    capture.project_id
                ),
            )
            if registration.recovery.model_dump(
                exclude={"configuration", "configuration_sha256"}
            ) != recovery.model_dump(
                exclude={"configuration", "configuration_sha256"}
            ) or not recovery.configuration.matches_configuration(
                registration.recovery.configuration
            ):
                raise RestoreRefused(
                    "Existing project checkout authority differs from the protected archive."
                )
            verify_checkout_identities(
                registration.recovery,
                {card.machine_id: card for card in existing_cards},
            )
            # The current typed provisioning owner already proves these exact
            # checkouts, host/account routes, and credentials. No Git mutation.
            continue
        machines = {m.machine_id: m for m in recovery.machines}
        for repository in recovery.repositories:
            machine = _recovery_machine(machines[repository.machine_id], cards)
            saved = next(
                (
                    p
                    for p in progress
                    if p.project_id == capture.project_id and p.repository_alias == repository.alias
                ),
                None,
            )
            archived = (
                {
                    e.source_relative_path: (e.sha256, e.size_bytes)
                    for e in capture.files
                    if e.source_relative_path.startswith(".research/")
                }
                if repository.alias == recovery.configuration.state_repository
                else {}
            )
            if repository.repository is None:
                if saved is not None and saved.source != "server_only":
                    raise RestoreRefused("Server-only restore progress carries GitHub authority.")
                commit = (
                    _recover_adopted(checkouts, machine, repository, saved)
                    if repository.adopted
                    else _recover_server_only(checkouts, machine, repository, saved, archived)
                )
                if saved is None:
                    progress.append(
                        RestoreRepositoryRecovery(
                            project_id=capture.project_id,
                            repository_alias=repository.alias,
                            machine_id=repository.machine_id,
                            source="server_only",
                            state="checkout_ready",
                            central_root=machine.central_root,
                            repository_path=repository.resolved_path,
                            checkout_disposition=(
                                "reused_existing" if repository.adopted else "request_created"
                            ),
                            checkout_commit=commit,
                        )
                    )
                    return {
                        "version": 1,
                        "status": "continue",
                        "progress": [p.model_dump(mode="json") for p in progress],
                    }
                continue
            if saved is not None and saved.source != "github":
                raise RestoreRefused("GitHub restore progress has a different source.")
            if saved is None:
                credentials.preflight_recovery_key(
                    machine,
                    space_id=manifest.space_id,
                    project_id=capture.project_id,
                    repository_alias=repository.alias,
                )
                progress.append(
                    RestoreRepositoryRecovery(
                        project_id=capture.project_id,
                        repository_alias=repository.alias,
                        machine_id=repository.machine_id,
                        state="key_started",
                    )
                )
                return {
                    "version": 1,
                    "status": "continue",
                    "progress": [p.model_dump(mode="json") for p in progress],
                }
            material = credentials.prepare_recovery_key(
                machine,
                repository.repository,
                space_id=manifest.space_id,
                project_id=capture.project_id,
                repository_alias=repository.alias,
            )
            if material.public_key_fingerprint == repository.public_key_fingerprint:
                raise RestoreRefused("Fresh checkout reused archived deploy-key authority.")
            if saved.state == "key_started":
                progress[progress.index(saved)] = saved.model_copy(
                    update={
                        "state": "key_ready",
                        "deploy_key_label": material.label,
                        "deploy_public_key": material.public_key,
                        "public_key_fingerprint": material.public_key_fingerprint,
                    }
                )
                return {
                    "version": 1,
                    "status": "continue",
                    "progress": [p.model_dump(mode="json") for p in progress],
                }
            if (saved.deploy_key_label, saved.deploy_public_key, saved.public_key_fingerprint) != (
                material.label,
                material.public_key,
                material.public_key_fingerprint,
            ):
                raise RestoreRefused("Fresh deploy-key identity changed after its saved proof.")
            if saved.state == "checkout_ready":
                from types import SimpleNamespace

                probe = SimpleNamespace(ready=True, commit=saved.probed_commit)
            else:
                probe = credentials.probe_write(
                    machine, material, request_id=request.preparation_id
                )
            if not probe.ready:
                if probe.status in {"cleanup_failed", "temporary_ref_conflict"}:
                    temporary_ref = probe.temporary_ref or "the request-scoped restore probe ref"
                    return _operator_reply(
                        request,
                        manifest,
                        members,
                        cards,
                        progress=progress,
                        message=probe.diagnostic,
                        actions=[
                            {
                                "kind": "external",
                                "instruction": f"Inspect {temporary_ref!r} in {repository.repository.identity}. Remove it only after proving it belongs to this restore write probe; otherwise preserve it and investigate the ownership conflict.",
                            }
                        ],
                    )
                if probe.status not in {"github_host_trust_needed", "github_grant_needed"}:
                    raise RestoreRefused(probe.diagnostic)
                step = restore_deploy_key_operator_step(
                    credentials, machine, material, number=1, resume_argv=request.resume_argv
                )
                return _operator_reply(
                    request,
                    manifest,
                    members,
                    cards,
                    progress=progress,
                    message=probe.diagnostic,
                    actions=[a.model_dump(mode="json") for a in step.actions],
                    extra_fields=step.fields,
                )
            result = checkouts.prepare_recovery(
                machine,
                material,
                project_id=capture.project_id,
                repository_alias=repository.alias,
                state_repository=repository.alias == recovery.configuration.state_repository,
                expected_head=probe.commit,
                retained_provisioning_commit=repository.git_commit,
                archived_research=archived,
            )
            if (
                result.repository_path != repository.resolved_path
                or result.central_root != machines[repository.machine_id].resolved_central_root
                or result.commit != probe.commit
            ):
                raise RestoreRefused("Reconstructed checkout differs from the archived target.")
            progress[progress.index(saved)] = saved.model_copy(
                update={
                    "state": "checkout_ready",
                    "probed_commit": probe.commit,
                    "central_root": result.central_root,
                    "repository_path": result.repository_path,
                    "checkout_disposition": result.checkout_disposition,
                    "checkout_commit": result.commit,
                }
            )
            if saved.state != "checkout_ready":
                return {
                    "version": 1,
                    "status": "continue",
                    "progress": [p.model_dump(mode="json") for p in progress],
                }
    return None


def _restore_paper_folder(folder, entries, payload) -> None:
    """Write the archived Paper folder into an empty folder; a kept folder stays as it is."""
    files = {}
    for entry in entries:
        if entry.group != "paper_folder":
            continue
        data = (payload / entry.archive_path).read_bytes()
        if (hashlib.sha256(data).hexdigest(), len(data)) != (entry.sha256, entry.size_bytes):
            raise RestoreRefused("An archived Paper file differs from its inventory.")
        files[PurePosixPath(entry.source_relative_path).relative_to("paper").as_posix()] = data
    if files:
        folder.install(files)


def _restore_project_bytes(
    owners, capture, payload, operation_projects, *, existing_remote, paper_folder
):
    entries = capture.files
    if existing_remote:
        owners.workspace.refresh()
        _verify_project_publication_bytes(owners.workspace, entries)
        return owners.history.materialize(write_outputs=False)
    _restore_paper_folder(paper_folder, entries, payload)
    canonical = {
        e.source_relative_path.removeprefix(".research/"): (
            payload / e.archive_path,
            e.sha256,
            e.size_bytes,
        )
        for e in entries
        if e.group == "canonical"
    }
    materialization = owners.history.restore_canonical_history(
        canonical, expected_main_head=capture.main_head, expected_branch_heads=capture.branch_heads
    )
    for entry in entries:
        source = payload / entry.archive_path
        arguments = {"expected_sha256": entry.sha256, "expected_size": entry.size_bytes}
        if entry.group == "chat":
            owners.service.restore_canonical_chat(
                source, operation_projects=operation_projects, **arguments
            )
        elif entry.group == "paper_introduction":
            owners.paper.restore_canonical(source, **arguments)
        elif entry.group == "paper_projection" or entry.group == "fact":
            owners.workspace.restore_exact_file(
                entry.source_relative_path.removeprefix(".research/"), source, **arguments
            )
        elif entry.group == "kept_artifact":
            owners.workspace.restore_kept_artifact(
                PurePosixPath(entry.source_relative_path).name, source, **arguments
            )
        elif entry.group == "legacy_kept_result_view":
            owners.workspace.restore_kept_result_view(
                PurePosixPath(entry.source_relative_path).name, source, **arguments
            )
    if owners.workspace.remote:
        owners.workspace.refresh()
    _verify_project_publication_bytes(owners.workspace, entries)
    return materialization


def _verify_project_publication_bytes(workspace, entries) -> None:
    for entry in entries:
        relative = PurePosixPath(entry.source_relative_path)
        if entry.group == "paper_folder":
            continue
        if entry.group in {"kept_artifact", "legacy_kept_result_view"}:
            if entry.group == "kept_artifact":
                data = workspace.read_kept_artifact(
                    relative.name,
                    max_bytes=max(1, entry.size_bytes),
                )
            else:
                data = workspace.read_kept_result_view(
                    relative.name,
                    max_bytes=max(1, entry.size_bytes),
                )
            observed = (hashlib.sha256(data).hexdigest(), len(data))
        else:
            if relative.parts[0] != ".research":
                raise RestoreRefused("A canonical project byte has an invalid restore path.")
            destination = workspace.root.joinpath(*relative.parts[1:])
            observed = _hash_regular_file(destination)
        if observed != (entry.sha256, entry.size_bytes):
            raise RestoreRefused(
                "A restored project file changed before final publication readback."
            )


def prepare_restore(request: RestorePrepareRequest) -> dict[str, object]:
    import shutil
    from datetime import UTC

    from rcp.__main__ import instance_lock
    from rcp.paper.folder import paper_folders
    from rcp.projects import (
        complete_restored_project_publication,
        rebind_restored_project_registration,
        restored_project_owners,
    )
    from rcp.server_ops.application_snapshot import _set_private_directory_modes, copy_proof_tree
    from rcp.server_ops.application_validation import (
        CandidateRehearsalRefused,
        copy_backup_app_data_files,
    )
    from rcp.server_ops.backup_capture import (
        BackupSnapshotProjectInventory,
        BackupSQLiteCaptureReceipt,
        _safe_project_locator,
        write_immutable_backup_receipt,
    )
    from rcp.server_ops.backup_models import BackupFileEntry, inspect_app_data_capture_plan
    from rcp.server_ops.backup_project_files import BackupProjectFileCaptureReceipt
    from rcp.server_ops.deployment import (
        ApplicationProof,
        _check_copy,
        _new_output,
        _private_ancestors,
        _publish_proof,
    )
    from rcp.sources.imported import ImportedProviderSourceInventory, ImportedProviderSourceStore

    data, output, plaintext = (
        Path(request.data_dir),
        Path(request.output_dir),
        Path(request.plaintext_path),
    )
    if request.confirmed_data_dir != str(data):
        raise RestoreRefused("Confirm the exact restore data directory before preparation.")
    _private_ancestors(data)
    _private_ancestors(plaintext.parent)
    source_info = plaintext.lstat()
    if (
        source_info.st_uid not in {0, os.geteuid()}
        or source_info.st_mode & 0o022
        or source_info.st_nlink != 1
    ):
        raise RestoreRefused("Decrypted archive has unsafe ownership or metadata.")
    if _hash_regular_file(plaintext)[0] != request.plaintext_sha256:
        raise RestoreRefused("Decrypted protected archive digest changed.")
    if output == data or output.is_relative_to(data) or data.is_relative_to(output):
        raise RestoreRefused("Restore preparation overlaps live application state.")
    _new_output(output)
    payload = output / "archive"
    manifest, _ = _extract_verified_archive(
        plaintext, payload, expected_uid=os.geteuid(), expected_gid=os.getegid()
    )
    if manifest.encryption_recipient_fingerprint != request.recipient_fingerprint:
        raise RestoreRefused("Archive encryption recipient differs from the recovery identity.")
    archived_database = payload / manifest.sqlite_snapshot.archive_path
    _verify_sqlite_integrity(archived_database)
    if (
        _database_schema_sha256(archived_database) != manifest.database_schema_sha256
        or manifest.database_schema_sha256 not in SUPPORTED_RESTORE_DATABASE_SCHEMAS
    ):
        raise RestoreRefused("Protected archive SQLite schema is unsupported or changed.")
    app = output / "app-data"
    app.mkdir(mode=0o700)
    database = app / "rcp.sqlite3"
    shutil.copyfile(archived_database, database)
    database.chmod(0o600)
    with closing(sqlite3.connect(database)) as archived_connection:
        has_artifact_storage = (
            archived_connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'artifacts'"
            ).fetchone()
            is not None
        )
    if has_artifact_storage and "artifact_inventory" not in manifest.model_fields_set:
        raise RestoreRefused("An artifact-storage database requires its protected inventory.")
    detach_restore_database(
        database,
        confirmed_by=request.confirmed_by,
        detached_at=request.detached_at,
        restored_memory_projects={
            PurePosixPath(entry.source_relative_path).parts[1]
            for entry in manifest.app_data_files
            if entry.group == "local_memory"
        },
    )
    stale = request.remove_stale_member
    app_data_files = tuple(
        entry
        for entry in manifest.app_data_files
        if not (
            (
                entry.group == "space_thread"
                and PurePosixPath(entry.source_relative_path).parts[1] == stale
            )
            # Member memory notes: memory/members/<user_id>/...
            or (
                entry.group == "local_memory"
                and PurePosixPath(entry.source_relative_path).parts[1:3] == ("members", stale)
            )
        )
    )
    try:
        copy_backup_app_data_files(payload, app, app_data_files)
    except (OSError, CandidateRehearsalRefused) as exc:
        raise RestoreRefused("Captured application files failed restore verification.") from exc
    for item in manifest.artifact_inventory:
        source = payload / "artifacts" / item.artifact_id / item.file_id
        target = app / "artifacts" / item.artifact_id / item.file_id
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = target.with_suffix(".partial")
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    with closing(AppStore(database)) as store:
        cards = {card.machine_id: card for card in store.space_machines()}
        try:
            manifest = upgraded_backup_manifest(manifest, cards.values())
        except ValueError as exc:
            raise RestoreRefused(
                "An archived checkout machine has no machine in the archived space."
            ) from exc
        if any(
            machine.machine_id not in cards
            for project in manifest.projects
            if project.recovery is not None
            for machine in project.recovery.machines
        ):
            raise RestoreRefused(
                "An archived checkout machine has no machine in the archived space."
            )
        repository_identities = {
            (project.project_id, repository.alias): repository.machine_id
            for project in manifest.projects
            if project.recovery is not None
            for repository in project.recovery.repositories
        }
        if any(
            repository_identities.get((item.project_id, item.repository_alias)) != item.machine_id
            for item in request.progress
        ):
            raise RestoreRefused(
                "Saved restore progress does not match the archived repository inventory."
            )
        if "artifact_inventory" in manifest.model_fields_set:
            recorded = {
                (i.artifact_id, i.file_id, i.sha256, i.size_bytes)
                for i in store.artifact_inventory()
            }
            archived = {
                (i.artifact_id, i.file_id, i.sha256, i.size_bytes)
                for i in manifest.artifact_inventory
            }
            if recorded != archived:
                raise RestoreRefused("Artifact inventory differs from the protected database.")
        if (
            store.space_kind != "team"
            or store.space_id != manifest.space_id
            or store.space_name != manifest.space_name
        ):
            raise RestoreRefused("Archived SQLite identity differs from its protected manifest.")
        if request.remove_stale_member:
            preview = store.member_removal_preview(request.remove_stale_member)
            store.begin_member_removal(
                request.remove_stale_member, expected_boundary_sha256=preview.boundary_sha256
            )
            # Fencing changes only this copy; credentials wait for both confirmations.
            fence_member_provider_logins(store, request.remove_stale_member)
            store.complete_member_removal(request.remove_stale_member)
        members = tuple(
            RestoreMemberRosterEntry(
                member_id=m.member_id,
                display_name=m.display_name,
                active_token_ids=m.active_token_ids,
            )
            for m in store.active_team_member_authority()
        )
        if not members:
            raise RestoreRefused("Restored team must retain an active authenticating member.")
        authority = restore_old_authority_boundary(manifest, cards)
        roster = restore_member_roster_boundary(manifest.captured_at, members)
        if request.confirm_old_authority is not None and request.confirm_old_authority != authority:
            raise RestoreRefused("Archived authority changed after confirmation.")
        if request.confirm_member_roster is not None and request.confirm_member_roster != roster:
            raise RestoreRefused("Retained member authority changed after confirmation.")
        if (
            request.old_authority_disposition is None
            or request.confirm_old_authority is None
            or request.confirm_member_roster is None
        ):
            return _operator_reply(
                request,
                manifest,
                members,
                cards,
                message="Review the archived authority and retained member/token inventory, then confirm both exact boundaries.",
            )
        provider_cleanup_unreached = (
            delete_member_provider_credentials(store, request.remove_stale_member)
            if request.remove_stale_member
            else ()
        )
    with instance_lock(data, timeout=0), closing(store), ExitStack() as snapshots:
        from rcp.server_ops.deployment import InspectRequest, inspect

        previous = (
            AppStore.open_read_only_snapshot(data / "rcp.sqlite3")
            if inspect(InspectRequest(version=1, data_dir=str(data)))["status"]
            == "initialized_team"
            else None
        )
        if previous is not None:
            snapshots.callback(previous.close)
        progress_reply = _recover_repositories(request, manifest, previous, members, cards)
        if progress_reply is not None:
            return progress_reply
        for capture in manifest.imported_sources:
            if capture.present:
                expected = ImportedProviderSourceInventory.model_validate(
                    capture.inventory.model_dump()
                )
                ImportedProviderSourceStore(app, capture.project_id).publish_snapshot(
                    payload / "project-sources" / capture.project_id / "provider-history",
                    expected,
                )
        operation_projects = {
            task.operation_id: task.project_id
            for p in manifest.projects
            for task in store.all_project_agent_tasks(p.project_id)
        }
        roots = [{"live": str(data), "payload": str(app)}]
        extra_previous = []
        preserve_roots = []
        known = {r["live"] for r in request.previous_roots}
        for capture in manifest.projects:
            if capture.status != "captured":
                store.mark_uncaptured_project_unavailable_for_restore(
                    capture.project_id,
                    diagnostic=capture.unavailable_reason or "project capture failed",
                )
                continue
            recovery = capture.recovery
            assert recovery is not None
            repository_paths = {r.alias: r.resolved_path for r in recovery.repositories}
            record = rebind_restored_project_registration(
                store,
                capture,
                repository_paths=repository_paths,
                data_dir=app,
                uid=os.geteuid(),
                gid=os.getegid(),
            )
            state_remote = record.state_machine_id != BACKEND_MACHINE_ID
            if state_remote:
                # Bootstrap bytes are staged under app-data, but stored locator
                # must name their eventual selected live location.
                new_locator = str(data / Path(record.locator).relative_to(app))
                workspace_root = None
            else:
                workspace_root = output / "projects" / capture.project_id / ".research"
                workspace_root.parent.mkdir(parents=True, mode=0o700)
                workspace_root.mkdir(mode=0o700)
            archived_manifest = next(
                e
                for e in capture.files
                if e.group == "canonical" and e.source_relative_path == ".research/manifest.toml"
            )
            owners = restored_project_owners(
                store,
                capture,
                archived_manifest=payload / archived_manifest.archive_path,
                data_dir=app,
                local_home=Path.home(),
                local_workspace_root=workspace_root,
            )
            materialization = _restore_project_bytes(
                owners,
                capture,
                payload,
                operation_projects,
                existing_remote=state_remote
                and previous is not None
                and previous.project(capture.project_id) is not None,
                paper_folder=paper_folders(store, app)(capture.project_id),
            )
            complete_restored_project_publication(store, capture, owners, materialization)
            _record_restored_checkout_proofs(store, app, capture, request.progress)
            if state_remote:
                with closing(sqlite3.connect(database)) as connection, connection:
                    connection.execute(
                        "UPDATE projects SET locator=? WHERE project_id=?",
                        (new_locator, record.project_id),
                    )
            if workspace_root is not None:
                for name in (".research", "artifacts", "views"):
                    candidate_root = workspace_root.parent / name
                    live = Path(record.state_path).parent / name
                    if name != ".research" and not candidate_root.exists() and not live.exists():
                        continue
                    candidate_root.mkdir(mode=0o700, exist_ok=True)
                    _private_ancestors(live.parent)
                    if str(live) not in known:
                        extra_previous.append({"live": str(live)})
                        known.add(str(live))
                    if name in {"artifacts", "views"}:
                        preserve_roots.append({"live": str(live), "payload": str(candidate_root)})
                    roots.append({"live": str(live), "payload": str(candidate_root)})
        for old in request.previous_roots:
            if old["live"] not in {r["live"] for r in roots}:
                empty = output / "empty" / str(len(roots))
                empty.mkdir(mode=0o700, parents=True)
                roots.append({"live": old["live"], "payload": str(empty)})
        # A candidate capture keeps original archive paths while replacing only
        # its SQLite entry with the detached, rebound, migrated candidate.
        capture_id = str(uuid.uuid4())
        capture_root = output / f"backup-{capture_id}"
        copy_proof_tree(payload, capture_root)
        snapshot = capture_root / "rcp.sqlite3"
        store.online_snapshot(snapshot)
        inventory = tuple(store.artifact_inventory())
        for entry in inventory:
            write_artifact_file(capture_root, entry, store.artifact_file_path(entry).read_bytes())
        digest, size = _hash_regular_file(snapshot)
        inventories = []
        for project in manifest.projects:
            record = store.project(project.project_id)
            if record is None:
                raise RestoreRefused("The restored project registration is missing.")
            captured = project.status == "captured"
            try:
                inventories.append(
                    BackupSnapshotProjectInventory(
                        project_id=project.project_id,
                        home_space_id=project.home_space_id,
                        locator=record.locator
                        if captured
                        else _safe_project_locator(record.locator),
                        status="capturable" if captured else "uncaptured",
                        recovery=project.recovery if captured else None,
                        task_operation_ids=tuple(
                            sorted(
                                t.operation_id
                                for t in store.all_project_agent_tasks(project.project_id)
                            )
                        )
                        if captured
                        else (),
                        unavailable_reason=project.unavailable_reason if not captured else None,
                        unavailable_at=project.unavailable_at if not captured else None,
                    )
                )
            except ValueError as exc:
                raise RestoreRefused("The restored project inventory is invalid.") from exc
        plan = inspect_app_data_capture_plan(app).model_copy(
            update={"data_dir": str(data), "database_path": str(data / "rcp.sqlite3")}
        )
        sqlite_receipt = BackupSQLiteCaptureReceipt(
            capture_id=capture_id,
            captured_at=request.detached_at,
            rcp_source_commit=request.source_commit,
            space_id=store.space_id,
            space_name=store.space_name,
            snapshot_path=str(snapshot),
            database_schema_sha256=_database_schema_sha256(snapshot),
            sqlite_snapshot=BackupFileEntry(
                archive_path="database/rcp.sqlite3",
                source_relative_path="rcp.sqlite3",
                group="sqlite_snapshot",
                sha256=digest,
                size_bytes=size,
            ),
            app_data_plan=plan,
            projects=tuple(inventories),
            artifact_inventory=inventory,
            status="partial"
            if any(p.status == "uncaptured" for p in manifest.projects)
            else "complete",
        )
        sqlite_digest = write_immutable_backup_receipt(
            capture_root / "sqlite-capture.json", sqlite_receipt
        )
        projects = BackupProjectFileCaptureReceipt(
            capture_id=capture_id,
            captured_at=request.detached_at,
            completed_at=datetime.now(UTC),
            rcp_source_commit=request.source_commit,
            space_id=store.space_id,
            sqlite_receipt_sha256=sqlite_digest,
            sqlite_snapshot_sha256=digest,
            sqlite_capture_status=sqlite_receipt.status,
            projects=manifest.projects,
            imported_sources=manifest.imported_sources,
            app_data_files=app_data_files,
            status=sqlite_receipt.status,
        )
        project_digest = write_immutable_backup_receipt(
            capture_root / "project-files.json", projects
        )
        boundary = _canonical_sha256(
            {"sqlite": sqlite_digest, "projects": project_digest, "roots": roots}
        )
        baseline = _check_copy(
            output / "baseline",
            sqlite_receipt,
            sqlite_digest,
            projects,
            project_digest,
            capture_root,
            # A restored archive carries no display caches; projects rebuild them.
            None,
        )
        proof = ApplicationProof(
            boundary_sha256=boundary,
            capture_root=str(capture_root),
            sqlite_receipt=sqlite_receipt,
            sqlite_receipt_sha256=sqlite_digest,
            project_receipt=projects,
            project_receipt_sha256=project_digest,
            read_model=baseline,
        )
        proof_path = output / "proof.json"
        proof_digest = _publish_proof(proof_path, proof)
        # Publish a standalone database, including every candidate WAL write.
        store.close()
        _set_private_directory_modes(output)
        _fsync_tree(output)
        return {
            "version": 1,
            "status": "prepared",
            "provider_cleanup_unreached": list(provider_cleanup_unreached),
            "boundary_sha256": boundary,
            "roots": roots,
            "extra_previous_roots": extra_previous,
            "preserve_roots": preserve_roots,
            "proof_path": str(proof_path),
            "proof_sha256": proof_digest,
        }
